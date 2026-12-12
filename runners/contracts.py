"""STEP 6.1 versioned records and approved plan verification."""

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
import json
from pathlib import Path
import re
import stat

from .budget import Limits
from .integrity import UNKNOWN, checked_path, json_sha256, read_regular, sha256


SCHEMA_VERSION = 1
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
LEGACY_LOCATION = re.compile(r"([^:]+):([1-9][0-9]*)(?:-([1-9][0-9]*))?")
DIGEST = re.compile(r"[0-9a-f]{64}")
CASE_KINDS = ("normal", "exception", "boundary", "regression")


class ContractError(ValueError):
    def __init__(self, code, detail):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


class Axis(StrEnum):
    CLI = "cli_execution"
    INJECTION = "skill_injection"
    DISCOVERY = "skill_discovery"
    RESPONSE = "final_response"
    REQUIRED_TOOLS = "required_tools"
    OPTIONAL_TOOLS = "optional_tools"
    EXPECTED = "expected_behavior"
    SEMANTIC = "semantic_expectations"
    ENVIRONMENT = "environment"
    TRACE_SCHEMA = "trace_schema"
    RESPONSE_STRUCTURE = "response_structure"
    RESPONSE_SCHEMA = "response_schema"
    FORBIDDEN_TOOLS = "forbidden_tools"
    ORIGINAL = "original_integrity"
    EXECUTION = "execution_integrity"
    EVIDENCE = "evidence_completeness"


AXIS_STATUSES = {"PASS", "FAIL", "BLOCKED", "DEGRADED", "INCONCLUSIVE", "NOT_APPLICABLE", UNKNOWN}


def strict_json(data):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ContractError("DUPLICATE_FIELD", key)
            value[key] = item
        return value

    def invalid_constant(_):
        raise ContractError("INVALID_JSON", "Nonfinite numbers are unsupported")

    try:
        text = data.decode("utf-8") if isinstance(data, bytes) else data
        result = json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant)
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return result
    except ContractError:
        raise
    except (ValueError, RecursionError) as error:
        raise ContractError("INVALID_JSON", "Invalid UTF-8 or JSON value") from error


def require_fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise ContractError("INVALID_FIELDS", f"Required fields: {', '.join(required)}")


def version(value):
    if type(value) is not int or value != SCHEMA_VERSION:
        raise ContractError("UNSUPPORTED_SCHEMA", "Expected schema_version 1")


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ContractError("INVALID_ID", "Expected a stable identifier")
    return value


def register(registry, key, value):
    if key in registry:
        raise ContractError("DUPLICATE_ID", key)
    registry[key] = value


def read_relative(root, location):
    try:
        return read_regular(checked_path(root, location, stat.S_ISREG))
    except (OSError, ValueError) as error:
        raise ContractError("BROKEN_REFERENCE", "Referenced file is missing or unreadable") from error


@dataclass(frozen=True)
class SourceRef:
    path: str
    first_line: int
    last_line: int
    sha256: str

    def verify(self, root, manifest):
        if not isinstance(self.path, str) or self.path not in manifest:
            raise ContractError("BROKEN_REFERENCE", "Source path is outside the verified manifest")
        data = read_relative(root, self.path)
        if (not isinstance(self.sha256, str) or not DIGEST.fullmatch(self.sha256)
                or (len(data), self.sha256) != manifest[self.path] or sha256(data) != self.sha256):
            raise ContractError("SOURCE_CHANGED", "Source hash differs from the verified manifest")
        try:
            lines = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        except UnicodeError as error:
            raise ContractError("BROKEN_REFERENCE", "Source lines require UTF-8") from error
        count = len(lines) - (lines[-1] == "")
        if (type(self.first_line) is not int or type(self.last_line) is not int
                or not 1 <= self.first_line <= self.last_line <= count):
            raise ContractError("BROKEN_REFERENCE", "Source line range does not exist")


def verify_legacy_references(root, references, manifest):
    for reference in references:
        match = LEGACY_LOCATION.fullmatch(reference)
        if not match or match[1] not in manifest:
            raise ContractError("BROKEN_REFERENCE", "Legacy requirement source is outside the verified manifest")
        SourceRef(match[1], int(match[2]), int(match[3] or match[2]), manifest[match[1]][1]).verify(root, manifest)


@dataclass(frozen=True)
class Requirement:
    schema_version: int
    requirement_id: str
    skill_id: str
    statement: str
    level: str
    observation: str
    source: SourceRef
    conditions: str | None = None
    importance: str | None = None
    ambiguity: str | None = None

    @classmethod
    def load(cls, record, root, manifest, skill_id):
        require_fields(record, ("schema_version", "requirement_id", "skill_id", "statement",
                                "level", "observation", "source"), ("conditions", "importance", "ambiguity"))
        version(record["schema_version"])
        identifier(record["requirement_id"])
        if (record["skill_id"] != skill_id or record["level"] not in ("must", "should", "forbidden")
                or record["observation"] not in ("deterministic", "semantic", "manual", "unobservable")
                or any(not isinstance(record[key], str) or not record[key].strip()
                       for key in ("statement", "conditions", "importance", "ambiguity") if key in record)):
            raise ContractError("INVALID_REQUIREMENT", record["requirement_id"])
        require_fields(record["source"], ("path", "first_line", "last_line", "sha256"))
        source = SourceRef(**record["source"])
        source.verify(root, manifest)
        return cls(**{**record, "source": source})


@dataclass(frozen=True)
class FrozenCase:
    schema_version: int
    test_id: str
    dataset_line: int
    requirement_ids: tuple[str, ...]
    kind: str
    assertions: tuple[dict, ...]
    rubric_sha256: str
    input_sha256: str
    expected_sha256: str
    runtime_sha256: str


def runtime_digest(request):
    fields = ("target_id", "test_id", "skill_name", "invocation_mode", "prompt", "source_hash", "skill_manifest",
              "plugin_name", "plugin_version", "executable", "verified_version", "sandbox_mode", "timeout_seconds",
              "required_tools", "optional_tools", "required_platform", "network_required", "required_env",
              "max_attempts", "retry_on", "skip_reason")
    values = {key: getattr(request, key) for key in fields}
    if request.windows_profile != "elevated":
        values["windows_profile"] = request.windows_profile
    if request.limits != Limits():
        values["budget"] = asdict(request.limits)
    return json_sha256(values)


def expected_digest(request, expected):
    checks = {key: tuple(expected.get(key, ())) for key in ("response_contains", "response_excludes")}
    checks.update(response_sections=tuple(expected.get("response_sections", ())),
                  forbidden_tools=tuple(expected.get("forbidden_tools", ())))
    rule_case = request.rule_case
    if (any(getattr(request, key) != value for key, value in checks.items())
            or ("rules" in expected) != (rule_case is not None)
            or rule_case is not None and (
                rule_case["test_id"] != request.test_id
                or tuple(rule_case.get("required_tools", ())) != request.required_tools
                or request.prompt != f"${request.skill_name}\n\n{rule_case['input']}"
                or json_sha256(rule_case["expected"]) != json_sha256(expected)
            )
            or json_sha256(request.response_schema) != json_sha256(expected.get("response_schema"))):
        raise ContractError("EXPECTATIONS_CHANGED", request.test_id)
    return json_sha256(expected)


def validate_binding(binding, expected, requirements, assertion_ids):
    ids = binding["requirement_ids"]
    if not isinstance(ids, list) or not ids:
        raise ContractError("INVALID_FIELDS", "Each case needs requirement IDs")
    for key in ids:
        if identifier(key) not in requirements:
            raise ContractError("UNKNOWN_REQUIREMENT", key)
    if len(set(ids)) != len(ids):
        raise ContractError("DUPLICATE_ID", binding["test_id"] + " requirement_ids")
    assertions = binding["assertions"]
    if binding["kind"] not in CASE_KINDS or not isinstance(assertions, list) or not assertions:
        raise ContractError("INVALID_FIELDS", "Each case needs a kind and assertions")
    for assertion in assertions:
        require_fields(assertion, ("assertion_id", "requirement_id", "expected_field"), ("rubric",))
        register(assertion_ids, identifier(assertion["assertion_id"]), assertion)
        key = identifier(assertion["requirement_id"])
        if key not in requirements:
            raise ContractError("UNKNOWN_REQUIREMENT", key)
        field = assertion["expected_field"]
        if key not in ids or not isinstance(field, str) or field not in expected:
            raise ContractError("BROKEN_REFERENCE", assertion["assertion_id"])
        if "rubric" in assertion and (not isinstance(assertion["rubric"], str) or not assertion["rubric"].strip()):
            raise ContractError("INVALID_FIELDS", "Rubric must be nonempty text")
    return ids, assertions


def make_plan(spec, requests, rows):
    require_fields(spec, ("schema_version", "approved_at", "requirements", "cases"))
    version(spec["schema_version"])
    try:
        if datetime.fromisoformat(spec["approved_at"]).utcoffset() is None:
            raise ValueError
    except (ValueError, TypeError) as error:
        raise ContractError("INVALID_APPROVAL", "Expected an ISO 8601 timestamp with offset") from error
    if not isinstance(spec["requirements"], list) or not spec["requirements"] or not isinstance(spec["cases"], list):
        raise ContractError("INVALID_FIELDS", "Expected requirement and case lists")
    base = requests[0]
    prepared = base.prepared_inputs
    prefix = base.source_root.relative_to(base.project_root).as_posix()
    manifest = {f"{prefix}/{path}": entry for path, entry in prepared.source_manifest.items()}
    requirements = {}
    for record in spec["requirements"]:
        requirement = Requirement.load(record, base.project_root, manifest, base.skill_name)
        register(requirements, requirement.requirement_id, requirement)
    bindings = {}
    for binding in spec["cases"]:
        require_fields(binding, ("test_id", "requirement_ids", "kind", "assertions"))
        register(bindings, identifier(binding["test_id"]), binding)
    if bindings.keys() != {request.test_id for request in requests}:
        raise ContractError("BROKEN_REFERENCE", "Each dataset case must have exactly one binding")
    cases = []
    assertion_ids = {}
    for request, (line, row) in zip(requests, rows, strict=True):
        if row["test_id"] != request.test_id:
            raise ContractError("DATASET_CHANGED", "Dataset records changed during preparation")
        binding = bindings[request.test_id]
        ids, assertions = validate_binding(binding, row["expected"], requirements, assertion_ids)
        expected = expected_digest(request, row["expected"])
        if expected != request.prepared_inputs.expected_sha256:
            raise ContractError("EXPECTATIONS_CHANGED", request.test_id)
        cases.append(asdict(FrozenCase(
            SCHEMA_VERSION, request.test_id, line, tuple(ids), binding["kind"], tuple(assertions),
            json_sha256(assertions), request.prepared_inputs.input_sha256, expected, runtime_digest(request),
        )))
    return {
        "schema_version": SCHEMA_VERSION, "spec": spec, "target_id": base.target_id,
        "dataset": prepared.dataset_path.relative_to(base.project_root).as_posix(),
        "dataset_sha256": prepared.dataset_sha256, "source_sha256": base.source_hash,
        "source_metadata_sha256": prepared.metadata_sha256, "cases": cases,
    }


def plan_id(body):
    return "plan-" + json_sha256(body)


def plan_bytes(body):
    return (json.dumps(body, sort_keys=True, ensure_ascii=True, allow_nan=False, indent=2) + "\n").encode("utf-8")


@dataclass(frozen=True)
class PlanRef:
    schema_version: int
    plan_id: str
    path: Path
    sha256: str

    def record(self):
        return {"schema_version": self.schema_version, "plan_id": self.plan_id, "sha256": self.sha256}

    def read(self):
        version(self.schema_version)
        try:
            raw = read_regular(self.path)
        except (OSError, ValueError) as error:
            raise ContractError("BROKEN_REFERENCE", "Frozen plan cannot be read") from error
        if sha256(raw) != self.sha256:
            raise ContractError("PLAN_CHANGED", "Frozen plan bytes changed")
        body = strict_json(raw)
        require_fields(body, ("schema_version", "spec", "target_id", "dataset", "dataset_sha256",
                              "source_sha256", "source_metadata_sha256", "cases", "frozen_at"))
        version(body["schema_version"])
        if plan_id(body) != self.plan_id or raw != plan_bytes(body):
            raise ContractError("PLAN_CHANGED", "Frozen plan does not match the approved ID")
        return body


def verify_request(request):
    """Re-read the approved artifacts immediately before launch, including retries."""
    ref = request.plan_ref
    if ref is None:
        return
    body = ref.read()
    prepared = request.prepared_inputs
    if prepared is None or prepared.dataset_path != request.project_root / body["dataset"]:
        raise ContractError("PLAN_CHANGED", "Request dataset differs from the frozen plan")
    data = read_relative(request.project_root, body["dataset"])
    if sha256(data) != body["dataset_sha256"] or prepared.dataset_sha256 != body["dataset_sha256"]:
        raise ContractError("DATASET_CHANGED", "Frozen dataset bytes changed")
    case = next((case for case in body["cases"] if case["test_id"] == request.test_id), None)
    if case is None:
        raise ContractError("BROKEN_REFERENCE", "Request test ID is absent from the frozen plan")
    line = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").split("\n")[case["dataset_line"] - 1]
    expected = expected_digest(request, strict_json(line)["expected"])
    if expected != case["expected_sha256"] or expected != prepared.expected_sha256:
        raise ContractError("EXPECTATIONS_CHANGED", request.test_id)
    if (runtime_digest(request) != case["runtime_sha256"] or prepared.input_sha256 != case["input_sha256"]
            or prepared.metadata_sha256 != body["source_metadata_sha256"]
            or json_sha256(prepared.source_manifest) != body["source_sha256"]):
        raise ContractError("PLAN_CHANGED", "Prepared runtime parameters changed")
