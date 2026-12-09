from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import re
import stat
import uuid

import yaml

from runners.batch import run_batch
from runners.budget import Limits
from runners.codex_runner import RunRequest, file_manifest, publish_run_json, redact
from runners.contracts import (
    IDENTIFIER, SCHEMA_VERSION, ContractError, PlanRef, make_plan, plan_bytes, plan_id, require_fields, strict_json,
    verify_legacy_references, verify_request,
)
from runners.drafting import coverage_gaps, generate_draft
from runners.integrity import PreparedInputs, checked_path, json_sha256, read_regular, regular, sha256
from runners.judge_adapter import JudgeOutput, openai_judge
from runners.registration import SKILL_NAME, register_package
from runners.qa_evidence import validate_response_schema
from runners.semantic import run_evaluation


ROOT = Path(__file__).resolve().parent


def yaml_mapping(path: Path) -> dict:
    with path.open(encoding="utf-8") as file:
        value = yaml.safe_load(file)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a YAML mapping in {path.name}")
    return value


def inside(parent: Path, value: str) -> Path:
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise ValueError("Expected a relative path")
    path = (parent / value).resolve()
    if path == parent or not path.is_relative_to(parent):
        raise ValueError("Configured path escapes its root")
    return path


def require_manifest(actual: dict, expected: dict, label: str) -> None:
    if actual != expected:
        missing = sorted(expected.keys() - actual.keys())
        extra = sorted(actual.keys() - expected.keys())
        changed = sorted(key for key in actual.keys() & expected.keys() if actual[key] != expected[key])
        raise ValueError(f"{label} mismatch (missing={missing}, extra={extra}, changed={changed})")


def load_target(target_id, root):
    if not IDENTIFIER.fullmatch(target_id):
        raise ValueError("Invalid target ID")
    try:
        path = checked_path(root, f"targets/{target_id}.yaml", stat.S_ISREG)
    except FileNotFoundError as error:
        raise ValueError(f"Unknown target: {target_id}") from error
    return yaml_mapping(path)


def metadata_directory(root, prefix):
    config = yaml_mapping(root / "config/qa-config.yaml")
    artifact_root = checked_path(root, config["artifact_root"], stat.S_ISDIR)
    metadata_root = artifact_root / "metadata"
    metadata_root.mkdir(exist_ok=True)
    regular(metadata_root, stat.S_ISDIR)
    directory = metadata_root / (prefix + "-" + uuid.uuid4().hex)
    directory.mkdir()
    return directory


def register_target(target_id, release_id, root=ROOT):
    directory = metadata_directory(root, "registration")
    api_key = os.environ.get("CODEX_API_KEY")
    checks = {}
    record = {"registration_id": directory.name, "target_id": target_id, "checks": checks}
    publish_run_json(directory / "registration-start.json", record, api_key)
    try:
        package = register_package(root, target_id, load_target(target_id, root), release_id, checks=checks)
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        publish_run_json(directory / "registration.json", {
            **record, "status": "REJECTED", "error": str(error),
        }, api_key)
        print(directory / "registration.json")
        raise
    return publish_run_json(directory / "registration.json", {
        **record, "status": "REGISTERED", "inventory": package.inventory,
    }, api_key)


def validate_case(case: object) -> None:
    if not isinstance(case, dict) or case.get("invocation") != "explicit_skill":
        raise ValueError("Invalid smoke invocation")
    if not isinstance(case.get("test_id"), str) or not IDENTIFIER.fullmatch(case["test_id"]):
        raise ValueError("Invalid test ID")
    if not isinstance(case.get("input"), str) or not case["input"].strip():
        raise ValueError("The smoke case requires a nonempty input")
    expected = case.get("expected")
    if not isinstance(expected, dict) or not isinstance(expected.get("expected_language"), str):
        raise ValueError("Missing expected behavior or language")
    for key in ("required_behaviors", "required_response_structure", "forbidden_behaviors",
                "source_requirement_references"):
        entries = expected.get(key)
        if not isinstance(entries, list) or not entries or any(
            not isinstance(entry, str) or not entry.strip() for entry in entries
        ):
            raise ValueError(f"Invalid expected behavior field: {key}")
    required = names(case, "required_tools", r"[a-z0-9][a-z0-9_-]*")
    optional = names(case, "optional_tools", r"[a-z0-9][a-z0-9_-]*")
    if set(required) & set(optional):
        raise ValueError("Required and optional tool lists must be disjoint")
    for key in ("target_id", "skill_name"):
        if key in case and (not isinstance(case[key], str) or not IDENTIFIER.fullmatch(case[key])):
            raise ValueError(f"Invalid {key}")
    env = case.get("environment", {})
    if not isinstance(env, dict) or set(env) - {"platform", "network", "required_env"}:
        raise ValueError("Invalid execution environment fields")
    if "platform" in env and env["platform"] not in ("win32", "linux", "darwin"):
        raise ValueError("Invalid environment.platform")
    if "network" in env and not isinstance(env["network"], bool):
        raise ValueError("environment.network must be a boolean")
    names(env, "required_env", r"[A-Za-z_][A-Za-z0-9_]*")
    if "timeout_seconds" in case and (type(case["timeout_seconds"]) is not int or case["timeout_seconds"] <= 0):
        raise ValueError("timeout_seconds must be a positive integer")
    retry = case.get("retry", {})
    if not isinstance(retry, dict) or set(retry) - {"max_attempts", "on"}:
        raise ValueError("Invalid retry policy")
    maximum = retry.get("max_attempts", 1)
    if type(maximum) is not int or not 1 <= maximum <= 3:
        raise ValueError("retry.max_attempts must be an integer from 1 through 3")
    on = names(retry, "on", r"timeout|transient_network_error")
    if maximum > 1 and not on:
        raise ValueError("Retry attempts beyond the first require a retryable status in retry.on")
    if "skip_reason" in case and (not isinstance(case["skip_reason"], str) or not case["skip_reason"].strip()):
        raise ValueError("skip_reason must contain a reason")
    for key in ("response_contains", "response_excludes", "response_sections"):
        values = expected.get(key, [])
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError(f"{key} must contain nonempty strings")
    if "response_schema" in expected:
        validate_response_schema(expected["response_schema"])
    forbidden = names(expected, "forbidden_tools", r"[a-z0-9][a-z0-9_-]*")
    if set(forbidden) & (set(required) | set(optional)):
        raise ValueError("forbidden_tools must be disjoint from required_tools and optional_tools")


def names(mapping, key, pattern):
    values = mapping.get(key, [])
    if (not isinstance(values, list)
            or any(not isinstance(value, str) or not re.fullmatch(pattern, value) for value in values)
            or len(values) != len(set(values))):
        raise ValueError(f"{key} must contain unique names matching {pattern}")
    return values


def load_cases(path: Path, data: bytes | None = None) -> list[dict]:
    return [case for _, case in case_rows(path, data)]


def case_rows(path: Path, data: bytes | None = None) -> list[tuple[int, dict]]:
    cases = []
    seen = set()
    data = read_regular(path) if data is None else data
    for number, line in enumerate(io.StringIO(data.decode("utf-8"), newline=None), start=1):
        if not line.strip():
            continue
        try:
            case = strict_json(line)
            validate_case(case)
            if case["test_id"] in seen:
                raise ContractError("DUPLICATE_ID", f"Duplicate test ID: {case['test_id']}")
        except ContractError as error:
            raise ContractError(error.code, f"{path.name}, line {number}: {error.detail}") from error
        except ValueError as error:
            raise ValueError(f"{path.name}, line {number}: {error}") from error
        cases.append((number, case))
        seen.add(case["test_id"])
    if not cases:
        raise ValueError("Smoke mode requires at least one JSONL record")
    return cases


def draft_target(target_id, skill_id, fixture_response, dataset=None, root=ROOT):
    directory = metadata_directory(root, "draft")

    def load_package():
        try:
            target = load_target(target_id, root)
        except yaml.YAMLError as error:
            raise ContractError("INVALID_TARGET", "Target configuration is not valid YAML") from error
        return register_package(root, target_id, target)

    def local_fixture(_request):
        return read_regular(fixture_response)

    try:
        return generate_draft(root, directory, target_id, skill_id, dataset, load_package, local_fixture,
                              case_rows, validate_case)
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError, KeyboardInterrupt):
        terminal = directory / "generation.json"
        print(terminal if terminal.exists() else directory / "generation-start.json")
        raise


def prepare_cases(target_id: str, root: Path = ROOT, dataset: str | None = None) -> list[RunRequest]:
    config = yaml_mapping(root / "config/qa-config.yaml")
    target = load_target(target_id, root)
    if config.get("runtime_engine") != "codex-cli" or config.get("sandbox_mode") != "read-only":
        raise ValueError("The runner requires Codex CLI and read-only sandbox")
    if config.get("auto_repair_max_iterations") != 3 or config.get("auto_publish") is not False:
        raise ValueError("Invalid future-phase constraints")
    for setting in ("codex_executable", "verified_cli_version"):
        if not isinstance(config.get(setting), str) or not config[setting].strip():
            raise ValueError(f"Invalid runtime setting: {setting}")
    timeout = config.get("timeout_seconds")
    limits = Limits.load(config.get("budget", {}))
    if type(timeout) is not int or timeout <= 0:
        raise ValueError("timeout_seconds must be a positive integer")
    skill_name = target["skill_name"]
    if not isinstance(skill_name, str) or not SKILL_NAME.fullmatch(skill_name):
        raise ValueError("Invalid Skill name")
    if target.get("invocation") != {"mode": "explicit_skill", "method": "codex_dollar_mention"}:
        raise ValueError("Unsupported explicit Skill invocation configuration")

    package = register_package(root, target_id, target)
    source = package.source
    entries = {skill["skill_id"]: skill["entry_point"]["path"] for skill in package.inventory["skills"]}
    if skill_name not in entries:
        raise ValueError("Source entry point does not match the configured Skill")
    prefix = entries[skill_name].removesuffix("SKILL.md")
    entry_files = {key.removeprefix(prefix): value for key, value in package.manifest.items() if key.startswith(prefix)}

    workspace_root = inside(root, config["workspace_root"])
    workspace = inside(root, target["runtime_workspace"])
    if not workspace.is_relative_to(workspace_root):
        raise ValueError("Target workspace is outside workspace_root")
    skill_copy = workspace / ".agents" / "skills" / skill_name
    require_manifest(file_manifest(skill_copy), entry_files, "Runtime Skill copy")
    dataset_path = inside(root, dataset if dataset is not None else target["smoke_dataset"])
    if dataset is not None and not dataset_path.is_relative_to((root / "datasets").resolve()):
        raise ValueError("Selected dataset must be within datasets/")
    dataset_bytes = read_regular(dataset_path)
    cases = load_cases(dataset_path, dataset_bytes)
    reference_root = source.relative_to(root).as_posix()
    reference_manifest = {f"{reference_root}/{name}": value for name, value in package.manifest.items()}
    for case in cases:
        if case.get("target_id", target_id) != target_id or case.get("skill_name", skill_name) != skill_name:
            raise ValueError(f"Case {case['test_id']} does not match the selected target and Skill")
        verify_legacy_references(root, case["expected"]["source_requirement_references"], reference_manifest)
    source_hash = package.inventory["manifest_sha256"]
    dataset_sha256 = sha256(dataset_bytes)
    return [RunRequest(
        project_root=root, artifact_root=inside(root, config["artifact_root"]),
        executable=config["codex_executable"], verified_version=config["verified_cli_version"],
        timeout_seconds=case.get("timeout_seconds", timeout), sandbox_mode=config["sandbox_mode"], target_id=target_id,
        test_id=case["test_id"], skill_name=skill_name, skill_copy=skill_copy,
        skill_manifest=entry_files, source_hash=source_hash,
        prompt=f"${skill_name}\n\n{case['input']}",
        plugin_name=package.display_name, plugin_version=package.inventory["plugin_version"],
        source_root=source, invocation_mode=case["invocation"],
        prepared_inputs=PreparedInputs(
            package.manifest, package.metadata_path, package.metadata_sha256, dataset_path, dataset_sha256,
            sha256(case["input"].encode("utf-8")), json_sha256(case["expected"]),
        ),
        required_tools=tuple(case.get("required_tools", ())),
        optional_tools=tuple(case.get("optional_tools", ())),
        response_contains=tuple(case["expected"].get("response_contains", ())),
        response_excludes=tuple(case["expected"].get("response_excludes", ())),
        response_sections=tuple(case["expected"].get("response_sections", ())),
        response_schema=case["expected"].get("response_schema"),
        forbidden_tools=tuple(case["expected"].get("forbidden_tools", ())),
        limits=limits,
        required_platform=case.get("environment", {}).get("platform"),
        network_required=case.get("environment", {}).get("network", False),
        required_env=tuple(case.get("environment", {}).get("required_env", ())),
        max_attempts=case.get("retry", {}).get("max_attempts", 1),
        retry_on=tuple(case.get("retry", {}).get("on", ())),
        skip_reason=case.get("skip_reason"),
    ) for case in cases]


def prepare(target_id: str, root: Path = ROOT) -> RunRequest:
    """Prepare the first case for callers that only need the target runtime configuration."""
    return prepare_cases(target_id, root)[0]


def build_plan(target_id, root, dataset, spec):
    requests = prepare_cases(target_id, root, dataset)
    prepared = requests[0].prepared_inputs
    data = read_regular(prepared.dataset_path)
    if sha256(data) != prepared.dataset_sha256:
        raise ContractError("DATASET_CHANGED", "Dataset bytes changed during preparation")
    body = make_plan(spec, requests, case_rows(prepared.dataset_path, data))
    return body, requests


def freeze_plan(target_id, dataset, spec_path, output, root=ROOT):
    spec = strict_json(read_regular(spec_path))
    require_fields(spec, ("schema_version", "approved_at", "requirements", "cases"))
    body, requests = build_plan(target_id, root, dataset, spec)
    covered = {assertion["requirement_id"] for case, request in zip(body["cases"], requests, strict=True)
               if not request.skip_reason for assertion in case["assertions"]}
    gaps = coverage_gaps(spec["requirements"], covered)
    if gaps:
        raise ContractError("REQUIRED_COVERAGE_GAP", ", ".join(gaps))
    body["frozen_at"] = datetime.now(timezone.utc).isoformat()
    data = plan_bytes(body)
    # An approved plan is never updated in place.
    with output.open("xb") as file:
        file.write(data)
    return PlanRef(SCHEMA_VERSION, plan_id(body), output, sha256(data))


def prepare_plan(target_id, path, approved_id, root=ROOT):
    ref = PlanRef(SCHEMA_VERSION, approved_id, path.absolute(), sha256(read_regular(path)))
    body = ref.read()
    if body["target_id"] != target_id:
        raise ContractError("BROKEN_REFERENCE", "Frozen plan target does not match")
    current, requests = build_plan(target_id, root, body["dataset"], body["spec"])
    if plan_bytes({**current, "frozen_at": body["frozen_at"]}) != plan_bytes(body):
        previous = {case["test_id"]: case["expected_sha256"] for case in body["cases"]}
        for case in current["cases"]:
            if case["test_id"] in previous and case["expected_sha256"] != previous[case["test_id"]]:
                raise ContractError("EXPECTATIONS_CHANGED", case["test_id"])
        code = "DATASET_CHANGED" if body["dataset_sha256"] != current["dataset_sha256"] else "PLAN_CHANGED"
        raise ContractError(code, "Current inputs differ from the frozen plan")
    bound = [replace(request, plan_ref=ref) for request in requests]
    for request in bound:
        verify_request(request)
    return bound


def main() -> int:
    parser = argparse.ArgumentParser(description="Register, draft, execute or evaluate Plugin QA.")
    parser.add_argument("--target", required=True, help="Target configuration ID")
    parser.add_argument("--mode", required=True, choices=("smoke", "register", "draft", "evaluate"))
    parser.add_argument("--batch-id", help="Preserved approved-plan batch to evaluate")
    parser.add_argument("--judge-model", help="Approved OpenAI evaluator model ID")
    parser.add_argument("--judge-fixture", type=Path, help="Local evaluation fixture with responses keyed by run ID")
    parser.add_argument("--previous-evaluation", help="Link a new evaluation to a previous evaluation ID")
    parser.add_argument("--release-id", help="Expected release identifier for local registration")
    parser.add_argument("--dataset", help="Override the smoke JSONL with a project path under datasets/")
    parser.add_argument("--skill", help="Inventoried Skill to use in draft mode")
    parser.add_argument("--fixture-response", type=Path, help="Local JSON response for the draft generator")
    parser.add_argument("--regression-dataset", help="Project-relative JSONL with existing cases for draft mode")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--freeze-plan", type=Path, metavar="OUTPUT", help="Freeze an approved plan without running")
    operation.add_argument("--plan", type=Path, help="Previously frozen plan for execution or evaluation")
    parser.add_argument("--plan-spec", type=Path, help="Approved requirement and assertion bindings for --freeze-plan")
    parser.add_argument("--plan-id", help="Approved plan ID required with --plan")
    args = parser.parse_args()
    draft_options = (args.skill, args.fixture_response, args.regression_dataset)
    plan_options = (args.dataset, args.freeze_plan, args.plan, args.plan_spec, args.plan_id)
    judge_options = (args.batch_id, args.judge_model, args.judge_fixture, args.previous_evaluation)
    if args.mode == "evaluate":
        if (not args.plan or not args.plan_id or not args.batch_id
                or bool(args.judge_model) == bool(args.judge_fixture)
                or args.release_id or args.dataset or args.plan_spec):
            parser.error("--mode evaluate requires --plan, --plan-id, --batch-id and one judge adapter")
    elif any(value is not None for value in judge_options):
        parser.error("Evaluation options require --mode evaluate")
    if args.mode == "draft":
        if not args.skill or not args.fixture_response or any(plan_options) or args.release_id is not None:
            parser.error("--mode draft requires --skill and --fixture-response and accepts no plan or runtime options")
    elif any(value is not None for value in draft_options):
        parser.error("--skill, --fixture-response and --regression-dataset require --mode draft")
    if args.mode == "register":
        if not args.release_id or any(plan_options):
            parser.error("--mode register requires --release-id and accepts no runtime or plan options")
    elif args.mode == "smoke" and args.release_id is not None:
        parser.error("--release-id requires --mode register")
    if bool(args.freeze_plan) != bool(args.plan_spec) or bool(args.plan) != bool(args.plan_id):
        parser.error("--freeze-plan requires --plan-spec, and --plan requires --plan-id")
    if args.plan and args.dataset:
        parser.error("--plan selects its own dataset")
    try:
        if args.mode == "evaluate":
            if args.judge_fixture:
                def adapter(_instructions, data):
                    fixture = strict_json(read_regular(args.judge_fixture))
                    return JudgeOutput(fixture[data["run_id"]], "local-fixture")
            else:
                def adapter(instructions, data):
                    return openai_judge(args.judge_model, instructions, data)
            path, code = run_evaluation(
                ROOT, metadata_directory(ROOT, "evaluation"), args.target, args.plan, args.plan_id, args.batch_id,
                args.judge_model or "local-fixture", "fixture" if args.judge_fixture else "openai", adapter,
                args.previous_evaluation,
            )
            print(path)
            print(path.with_name("report.md"))
            return code
        if args.mode == "register":
            print(register_target(args.target, args.release_id))
            return 0
        if args.mode == "draft":
            print(draft_target(args.target, args.skill, args.fixture_response, args.regression_dataset))
            return 0
        if args.freeze_plan:
            reference = freeze_plan(args.target, args.dataset, args.plan_spec, args.freeze_plan)
            print(reference.plan_id)
            print(reference.sha256)
            return 0
        requests = (prepare_plan(args.target, args.plan, args.plan_id) if args.plan else
                    prepare_cases(args.target, dataset=args.dataset))
        report, path = run_batch(requests)
    except KeyboardInterrupt:
        return 130
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        message = redact(str(error).encode("utf-8"), os.environ.get("CODEX_API_KEY")).decode("utf-8")
        parser.exit(2, f"qa error: {message}\n")
    for case in report["cases"]:
        attempt = case["attempts"][-1]
        print(f"{attempt['run_id']} {attempt['execution_status']} {case['verdict']}")
        print(attempt["artifact_paths"]["metadata"])
    print(" ".join(f"{verdict}={count}" for verdict, count in report["counts"].items()))
    print(path)
    print(path.with_name("report.md"))
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
