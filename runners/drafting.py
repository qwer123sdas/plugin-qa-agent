"""Build review-only drafts from a verified package and a local generator response."""

import os

from .codex_runner import publish_run_json, redact
from .contracts import (
    CASE_KINDS, LEGACY_LOCATION, SCHEMA_VERSION, ContractError, Requirement, identifier,
    read_relative, register, require_fields, strict_json, validate_binding, verify_legacy_references, version,
)
from .integrity import RunIntegrity, json_sha256, sha256, verdict


DETERMINISTIC_FIELDS = {"response_contains", "response_excludes"}
SEMANTIC_FIELDS = {"required_behaviors", "required_response_structure", "forbidden_behaviors", "expected_language"}
SOURCE_LIMIT = 128 * 1024
RESPONSE_LIMIT = 512 * 1024


def source_excerpts(root, package, skill_id, api_key):
    skill = next((item for item in package.inventory["skills"] if item["skill_id"] == skill_id), None)
    if skill is None:
        raise ContractError("UNKNOWN_SKILL", "Select a Skill from the verified inventory")
    paths = [skill["entry_point"], *skill["references"]]
    if sum(entry["size_bytes"] for entry in paths) > SOURCE_LIMIT:
        raise ContractError("SOURCE_LIMIT", "Selected Skill documents exceed the draft input limit")
    manifest, excerpts = {}, []
    for entry in paths:
        location = package.inventory["source"] + "/" + entry["path"]
        data = read_relative(root, location)
        size_digest = (len(data), sha256(data))
        if size_digest != (entry["size_bytes"], entry["sha256"]):
            raise ContractError("SOURCE_CHANGED", "Inventoried draft input changed")
        text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()
        excerpts.append({
            "path": location, "sha256": entry["sha256"],
            "lines": [redact(line.encode("utf-8"), api_key).decode("utf-8") for line in lines],
        })
        manifest[location] = size_digest
    return manifest, excerpts


def source_location(ref):
    lines = str(ref.first_line)
    if ref.first_line != ref.last_line:
        lines += f"-{ref.last_line}"
    return f"{ref.path}:{lines}"


def regression_sources_include(requirements, locations):
    ranges = [LEGACY_LOCATION.fullmatch(location).groups() for location in locations]
    return all(any(ref.path == path and int(first) <= ref.first_line <= ref.last_line <= int(last or first)
                   for path, first, last in ranges) for ref in requirements)


def coverage_gaps(requirements, covered):
    return sorted(item["requirement_id"] for item in requirements
                  if item["level"] in ("must", "forbidden")
                  and (item["requirement_id"] not in covered or item["observation"] == "unobservable"))


def contains_secret(value, api_key):
    if isinstance(value, str):
        data = value.encode("utf-8")
        return redact(data, api_key) != data
    if isinstance(value, dict):
        return any(contains_secret(key, api_key) or contains_secret(item, api_key) for key, item in value.items())
    if isinstance(value, list):
        return any(contains_secret(item, api_key) for item in value)
    return False


def validate_candidate(candidate, root, skill_id, manifest, regressions, validate_case):
    require_fields(candidate, ("schema_version", "requirements", "cases"))
    version(candidate["schema_version"])
    if any(not isinstance(candidate[key], list) or not candidate[key] for key in ("requirements", "cases")):
        raise ContractError("INVALID_FIELDS", "Draft requires nonempty requirement and case lists")

    requirements = {}
    for item in candidate["requirements"]:
        requirement = Requirement.load(item, root, manifest, skill_id)
        register(requirements, requirement.requirement_id, requirement)

    cases, assertion_ids, covered = {}, {}, set()
    kinds = set()
    for item in candidate["cases"]:
        require_fields(item, ("test_id", "requirement_ids", "kind", "assertions"), ("case",))
        test_id = identifier(item["test_id"])
        kind = item["kind"]
        if kind not in CASE_KINDS:
            raise ContractError("INVALID_FIELDS", "Unrecognized draft case kind")
        reference = None
        if kind == "regression":
            if "case" in item or test_id not in regressions:
                raise ContractError("BROKEN_REFERENCE", "Regression case must name an existing test without edits")
            row, reference = regressions[test_id]
            expected = row["expected"]
        else:
            if test_id in regressions:
                raise ContractError("DUPLICATE_ID", test_id)
            case = item.get("case")
            require_fields(case, ("invocation", "input", "expected"))
            require_fields(case["expected"], tuple(sorted(SEMANTIC_FIELDS)), tuple(sorted(DETERMINISTIC_FIELDS)))
            expected = case["expected"]

        ids, assertions = validate_binding(item, expected, requirements, assertion_ids)
        refs = [requirements[key].source for key in ids]
        locations = sorted({source_location(ref) for ref in refs})
        if reference is None:
            row = {"test_id": test_id, **case, "expected": {**expected, "source_requirement_references": locations}}
            validate_case(row)
        elif not regression_sources_include(refs, expected["source_requirement_references"]):
            raise ContractError("BROKEN_REFERENCE", "Regression source ranges must support the linked requirements")

        for assertion in assertions:
            key, field = assertion["requirement_id"], assertion["expected_field"]
            observation = requirements[key].observation
            fields = DETERMINISTIC_FIELDS if observation == "deterministic" else SEMANTIC_FIELDS
            condition = expected[field]
            if (field not in fields or not condition or "rubric" not in assertion
                    or (isinstance(condition, str) and not condition.strip())):
                raise ContractError("INVALID_ASSERTION", "Draft assertions require an applicable condition and rubric")
            if not row.get("skip_reason"):
                covered.add(key)
        if {assertion["requirement_id"] for assertion in assertions} != set(ids):
            raise ContractError("INVALID_ASSERTION", "Each linked requirement needs a rubric on the case")
        payload = {"regression": reference} if reference is not None else {"case": row}
        register(cases, test_id, {
            "binding": {key: value for key, value in item.items() if key != "case"},
            "source_requirement_references": locations, **payload,
        })
        kinds.add(kind)

    required_kinds = {"normal", "exception", "boundary"}
    if regressions:
        required_kinds.add("regression")
    if not required_kinds <= kinds:
        raise ContractError("MISSING_CASE_KIND", ", ".join(sorted(required_kinds - kinds)))
    return {
        "schema_version": SCHEMA_VERSION, "requirements": candidate["requirements"], "cases": list(cases.values()),
        "ambiguities": {key: item.ambiguity for key, item in requirements.items() if item.ambiguity},
        "required_coverage_gaps": coverage_gaps(candidate["requirements"], covered),
    }


def regression_rows(root, dataset, target_id, skill_id, manifest, case_rows):
    if dataset is None:
        return {}, None
    data = read_relative(root, dataset)
    digest = sha256(data)
    regressions = {}
    for line, row in case_rows(root / dataset, data):
        if row.get("target_id", target_id) != target_id or row.get("skill_name", skill_id) != skill_id:
            raise ContractError("BROKEN_REFERENCE", "Regression row belongs to a different target or Skill")
        verify_legacy_references(root, row["expected"]["source_requirement_references"], manifest)
        regressions[row["test_id"]] = (row, {
            "dataset": dataset, "dataset_sha256": digest, "dataset_line": line, "test_id": row["test_id"],
            "input_sha256": sha256(row["input"].encode("utf-8")), "expected_sha256": json_sha256(row["expected"]),
        })
    return regressions, digest


def generate_draft(root, directory, target_id, skill_id, dataset, load_package, adapter, case_rows, validate_case):
    api_key = os.environ.get("CODEX_API_KEY")
    terminal = directory / "generation.json"
    record = {
        "schema_version": SCHEMA_VERSION, "generation_id": directory.name, "target_id": target_id,
        "skill_id": skill_id, "adapter": "local_fixture", "model_calls": 0,
    }
    publish_run_json(directory / "generation-start.json", {**record, "status": "STARTED"}, api_key)
    stage = "inputs"
    try:
        package = load_package()
        manifest, excerpts = source_excerpts(root, package, skill_id, api_key)
        regressions, digest = regression_rows(root, dataset, target_id, skill_id, manifest, case_rows)
        record.update(
            release_id=package.inventory["release_id"], manifest_sha256=package.inventory["manifest_sha256"],
            source_metadata_sha256=package.metadata_sha256, regression_dataset_sha256=digest,
        )
        request = {
            "schema_version": SCHEMA_VERSION, "target_id": target_id, "skill_id": skill_id,
            "untrusted_source_excerpts": excerpts,
            "regressions": [
                {**ref, "expected_fields": sorted(row["expected"]),
                 "source_requirement_references": row["expected"]["source_requirement_references"]}
                for row, ref in regressions.values()
            ],
        }
        stage = "adapter"
        try:
            raw = adapter(request)
        except Exception as error:
            raise ContractError("GENERATOR_FAILED", "Local draft adapter failed") from error
        stage = "validation"
        if not isinstance(raw, bytes) or len(raw) > RESPONSE_LIMIT:
            raise ContractError("INVALID_GENERATOR_OUTPUT", "Expected a bounded UTF-8 JSON response")
        record["response_sha256"] = sha256(raw)
        candidate = strict_json(raw)
        if contains_secret(candidate, api_key):
            raise ContractError("SECRET_IN_GENERATOR_OUTPUT", "Draft response contains credential-like data")
        draft = validate_candidate(candidate, root, skill_id, manifest, regressions, validate_case)
        check = RunIntegrity.source_snapshot(root, package.source, package.manifest,
                                             package.metadata_path, package.metadata_sha256)
        if verdict(check.values()) != "PASS":
            raise ContractError("SOURCE_CHANGED", "Package changed during draft generation")
        if dataset is not None and sha256(read_relative(root, dataset)) != digest:
            raise ContractError("DATASET_CHANGED", "Regression dataset changed during draft generation")
    except KeyboardInterrupt:
        publish_run_json(terminal, {**record, "status": "INTERRUPTED", "stage": stage}, api_key)
        raise
    except (OSError, KeyError, TypeError, ValueError) as error:
        publish_run_json(terminal, {
            **record, "status": "REJECTED", "stage": stage, "error_code": getattr(error, "code", type(error).__name__),
        }, api_key)
        raise
    return publish_run_json(terminal, {**record, "status": "DRAFT", "draft": draft}, api_key)
