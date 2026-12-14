from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
import uuid

import yaml

from runners import orchestrator, schedule
from runners.auto_repair import run_auto_repair
from runners.batch import run_batch
from runners.budget import Limits, SpendingLimits
from runners.candidate_repair import repair_candidate
from runners.codex_runner import RunRequest, file_manifest, publish_run_json, redact
from runners.contracts import (
    IDENTIFIER, SCHEMA_VERSION, ContractError, PlanRef, identifier, make_plan, plan_bytes, plan_id, require_fields,
    strict_json,
    verify_legacy_references, verify_request,
)
from runners.drafting import coverage_gaps, generate_draft
from runners.failure_analysis import analyze_evaluation
from runners.integrity import PreparedInputs, checked_path, json_sha256, read_regular, regular, sha256
from runners.judge_adapter import JudgeOutput, openai_judge
from runners.registration import SKILL_NAME, register_package
from runners.recovery import LaunchBlocked, execution_lock
from runners.regression import run_regression
from runners.qa_evidence import validate_response_schema
from runners.rule_evaluation import case_rules, evaluate_run
from runners.semantic import artifact_id, run_evaluation, secret_present, valid_model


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
    case_rules(expected, required)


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
    windows_profile = config.get("windows_profile", "elevated")
    if windows_profile not in ("elevated", "mxc"):
        raise ValueError("Invalid Windows runtime profile")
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
        windows_profile=windows_profile,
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
        rule_case=case if "rules" in case["expected"] else None,
    ) for case in cases]


def prepare(target_id: str, root: Path = ROOT) -> RunRequest:
    """Prepare the first case for callers that only need the target runtime configuration."""
    return prepare_cases(target_id, root)[0]


def build_plan(target_id, root, dataset, spec, verified_version=None):
    requests = prepare_cases(target_id, root, dataset)
    if verified_version is not None:
        requests = [replace(request, verified_version=verified_version) for request in requests]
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


def prepare_plan(target_id, path, approved_id, root=ROOT, *, verified_version=None):
    ref = PlanRef(SCHEMA_VERSION, approved_id, path.absolute(), sha256(read_regular(path)))
    body = ref.read()
    if body["target_id"] != target_id:
        raise ContractError("BROKEN_REFERENCE", "Frozen plan target does not match")
    current, requests = build_plan(target_id, root, body["dataset"], body["spec"], verified_version)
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


def replay_rules(target, run_id, test_id, dataset=None, artifact_root=None, root=ROOT):
    identifier(target)
    identifier(run_id)
    identifier(test_id)
    config = yaml_mapping(root / "config/qa-config.yaml")
    evidence_root = checked_path(root, artifact_root or config["artifact_root"], stat.S_ISDIR)
    dataset = dataset or load_target(target, root)["smoke_dataset"]
    cases = load_cases(checked_path(root, dataset, stat.S_ISREG))
    case = next((case for case in cases if case["test_id"] == test_id), None)
    if case is None:
        raise ContractError("CASE_MISMATCH", "Test ID is absent from the selected dataset")
    report = evaluate_run(evidence_root, run_id, target, case)
    report["artifact_root"] = evidence_root.relative_to(root).as_posix()
    directory = metadata_directory(root, "rules")
    path = directory / "evaluation.json"
    publish_run_json(path, report, os.environ.get("CODEX_API_KEY"))
    return path, report["verdict"]


def pipeline_command(args, root=ROOT):
    config_path = root / "config/qa-config.yaml"
    config = yaml_mapping(config_path)
    target = load_target(args.target, root)
    artifacts = checked_path(root, config["artifact_root"], stat.S_ISDIR)
    protected = [inside(root, target[field]) for field in ("original_source", "source_metadata", "runtime_workspace")
                 if field in target]
    protected.extend(root / name for name in ("datasets", "config", "targets", ".git", "runners", "tests"))
    if any(artifacts.is_relative_to(path) or path.is_relative_to(artifacts) for path in protected):
        raise ValueError("Artifact root overlaps protected pipeline inputs")
    if args.resume_pipeline:
        run_id = artifact_id(args.resume_pipeline, "pipeline-")
        directory = checked_path(artifacts, f"metadata/{run_id}", stat.S_ISDIR)
    else:
        directory = metadata_directory(root, "pipeline")
    print(directory.name, flush=True)
    with execution_lock(directory / "pipeline.lock"):
        definition = directory / "pipeline-start.json"
        policy = {"runtime_config": sha256(read_regular(config_path)), "target_config": json_sha256(target),
                  "judge_binding": schedule.judge_binding()}
        if args.resume_pipeline:
            options = schedule.read(definition)
            if options["target"] != args.target:
                raise ValueError("Pipeline belongs to a different target")
        else:
            mode = "evaluate" if args.evaluate_only else "regression" if args.regression_only else "full"
            options = {"version": 1, "target": args.target, "mode": mode, "no_repair": args.no_repair,
                       "judge_model": args.judge_model, "repair_model": args.repair_model,
                       "batch_id": args.batch_id, "repair_id": args.repair_id, "release_id": args.release_id,
                       "policy": policy}
            if args.preserved_regression:
                options["preserved_regression"] = orchestrator.bind_file(args.preserved_regression)
            if args.windows_profile:
                options["windows_profile"] = args.windows_profile
            if args.approved_cli_version:
                options["approved_cli_version"] = args.approved_cli_version
            if args.candidate_path:
                options["local_candidate"] = {"path": Path(args.candidate_path).as_posix(),
                                              "sha256": args.candidate_sha256}
                options["priority_cases"] = args.priority_case
            if args.fixture_response:
                options["skill"] = args.skill or target.get("skill_name")
                if not options["skill"]:
                    raise ValueError("Draft generation requires --skill for this target")
                options["draft"] = orchestrator.bind_file(args.fixture_response)
                options["regression_dataset"] = (orchestrator.bind_file(inside(root, args.regression_dataset))
                                                 if args.regression_dataset else None)
            schedule.write(definition, options)
        pipeline = orchestrator.Pipeline(root, directory, options, regression_stage=args.regression_stage,
                                         judge_attempt_limit=args.retry_rejected_judge or 1)
        try:
            contract_path = directory / "regression-contract.json"
            if args.execution_contract:
                if options["mode"] != "regression" or not options.get("local_candidate"):
                    raise ContractError("INVALID_EXECUTION_CONTRACT", "Execution contract requires local regression")
                supplied = orchestrator.bind_file(args.execution_contract)
                if contract_path.exists() and schedule.read(contract_path) != supplied:
                    raise ContractError("EXECUTION_CONTRACT_CHANGED", "Resume the version already bound to this pipeline")
            if options["policy"] != policy:
                raise ContractError("PIPELINE_INPUT_CHANGED", "Pipeline configuration changed")
            if args.regression_stage and "local_candidate" not in options:
                raise ContractError("INVALID_REGRESSION_STAGE", "Staged execution requires a local candidate")
            if args.retry_rejected_judge and options["mode"] != "regression":
                raise ContractError("INVALID_RETRY_POLICY", "Judge retry requires a regression pipeline")

            def register(location):
                checks = {}
                try:
                    package = register_package(root, args.target, target, options["release_id"], checks=checks)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    schedule.write(location / "registration.json", {"status": "REJECTED", "checks": checks,
                                                                    "error": getattr(error, "code", type(error).__name__)})
                    return None
                schedule.write(location / "registration.json", {"status": "REGISTERED", "checks": checks,
                                                                "inventory": package.inventory})
                return package

            package = None

            def acquire(location):
                nonlocal package
                package = register(location)

            source = pipeline.stage("source", pipeline.reserve("source", "registration"),
                                    "registration.json", acquire)
            if source["status"] != "REGISTERED":
                raise ContractError(source["error"], "Could not register the source snapshot")
            if package is None:
                package = register_package(root, args.target, target, options["release_id"])
            inventory = {key: val for key, val in package.inventory.items() if key != "verified_at"}
            if inventory != {key: val for key, val in source["inventory"].items() if key != "verified_at"}:
                raise ContractError("SOURCE_CHANGED", "Registered package snapshot changed")

            if "draft" in options:
                def draft(location):
                    fixture = orchestrator.bound_file(options["draft"])
                    history = options["regression_dataset"]
                    dataset = orchestrator.bound_file(history).relative_to(root).as_posix() if history else None
                    raw = read_regular(fixture)
                    if sha256(raw) != options["draft"]["sha256"] or secret_present(strict_json(raw)):
                        raise ContractError("INVALID_DRAFT_INPUT", "Draft fixture changed or contains credential data")
                    generate_draft(root, location, args.target, options["skill"], dataset, lambda: package,
                                   lambda _: raw, case_rows, validate_case)

                result = pipeline.stage("draft", pipeline.reserve("draft", "draft"), "generation.json", draft,
                                        replace_interrupted=True)
                if result["status"] != "DRAFT":
                    raise ContractError("DRAFT_REJECTED", "Draft generation did not complete")

            approval_path = directory / "approval.json"
            if approval_path.exists() and (args.plan or args.plan_spec):
                raise ContractError("APPROVAL_ALREADY_BOUND", "Resume with the pipeline's recorded approval")
            if not approval_path.exists():
                if args.plan:
                    approval = {"plan": orchestrator.bind_file(args.plan), "plan_id": args.plan_id}
                elif args.plan_spec:
                    dataset = args.dataset or target["smoke_dataset"]
                    approval = {"spec": orchestrator.bind_file(args.plan_spec), "dataset": dataset,
                                "dataset_input": orchestrator.bind_file(inside(root, dataset))}
                else:
                    pipeline.stages["requirements"] = {"state": "AWAITING_APPROVAL"}
                    raise orchestrator.PendingApproval("APPROVED_PLAN_REQUIRED")
                schedule.write(approval_path, approval)
            approval = schedule.read(approval_path)
            if "plan" in approval:
                plan_path = orchestrator.bound_file(approval["plan"])
                approved_id = approval["plan_id"]
                approved = PlanRef(SCHEMA_VERSION, approved_id, plan_path, approval["plan"]["sha256"]).read()
                spec = approved["spec"]
            else:
                spec_path = orchestrator.bound_file(approval["spec"])
                orchestrator.bound_file(approval["dataset_input"])
                spec = strict_json(read_regular(spec_path))
                require_fields(spec, ("schema_version", "approved_at", "requirements", "cases"))
            if secret_present(spec):
                raise ContractError("INVALID_APPROVAL", "Approval contains credential material")

            def record_requirements(location):
                schedule.write(location / "requirements.json", {"status": "APPROVED",
                               "spec_sha256": json_sha256(spec), "requirements": spec["requirements"]})

            requirements = pipeline.stage("requirements", directory, "requirements.json", record_requirements)
            if requirements["spec_sha256"] != json_sha256(spec):
                raise ContractError("PLAN_CHANGED", "Approval differs from the requirement checkpoint")
            if "spec" in approval:
                plan_path = directory / "frozen-plan.json"
                if not plan_path.exists():
                    with TemporaryDirectory(dir=directory) as scratch:
                        reference = freeze_plan(args.target, approval["dataset"], spec_path,
                                                Path(scratch) / "plan.json", root)
                        frozen = reference.read()
                        if frozen["spec"] != spec:
                            raise ContractError("INPUT_CHANGED", "Approval changed while freezing the plan")
                        if frozen["dataset_sha256"] != approval["dataset_input"]["sha256"]:
                            raise ContractError("DATASET_CHANGED", "Dataset changed while freezing the plan")
                        reference.path.replace(plan_path)
                approved = strict_json(read_regular(plan_path))
                if approved["spec"] != spec or approved["dataset_sha256"] != approval["dataset_input"]["sha256"]:
                    raise ContractError("PLAN_CHANGED", "Frozen plan disagrees with the approval")
                approved_id = plan_id(approved)
            requests = prepare_plan(args.target, plan_path, approved_id, root,
                                    verified_version=options.get("approved_cli_version"))
            reference = requests[0].plan_ref
            if (requests[0].source_hash, requests[0].prepared_inputs.metadata_sha256) != (
                    inventory["manifest_sha256"], inventory["metadata_sha256"]):
                raise ContractError("SOURCE_CHANGED", "Runtime inputs differ from the registered snapshot")

            def record_plan(location):
                schedule.write(location / "plan-checkpoint.json", {"status": "FROZEN", "plan_ref": reference.record(),
                               "path": str(plan_path), "dataset": approved["dataset"],
                               "test_ids": [request.test_id for request in requests], "binding": schedule.binding(requests)})

            plan = pipeline.stage("plan", directory, "plan-checkpoint.json", record_plan)
            if (plan["plan_ref"], plan["binding"]) != (reference.record(), schedule.binding(requests)):
                raise ContractError("PLAN_CHANGED", "Prepared inputs differ from the pipeline checkpoint")
            options["target_config"] = target
            if args.execution_contract or contract_path.exists():
                from runners.execution_contract import ExecutionContract

                bound = supplied if args.execution_contract else schedule.read(contract_path)
                raw = read_regular(orchestrator.bound_file(bound))
                if sha256(raw) != bound["sha256"]:
                    raise ContractError("EXECUTION_CONTRACT_CHANGED", "Execution contract bytes changed")
                pipeline.execution_contract = ExecutionContract(root, raw, reference, options)
                recovery_path = directory / "judge-recovery.json"
                if recovery_path.exists():
                    pipeline.execution_contract.bind_judge_recovery(read_regular(recovery_path), reference, options)
                if not contract_path.exists():
                    schedule.write(contract_path, bound)
            archive_path = directory / "baseline-judge-archive.json"
            saved_archive = schedule.read(archive_path) if archive_path.is_file() else None
            if args.reuse_baseline_judges_from or saved_archive:
                source_id = artifact_id(args.reuse_baseline_judges_from or saved_archive["pipeline_id"], "pipeline-")
                source = checked_path(artifacts, f"metadata/{source_id}", stat.S_ISDIR)
                archived = schedule.read(source / "pipeline-start.json")
                archived_contract = schedule.read(source / "regression-contract.json")
                archived_contract_body = schedule.read(orchestrator.bound_file(archived_contract))
                if (source == directory or options["mode"] != "regression" or not pipeline.execution_contract
                        or pipeline.execution_contract.version != 3 or archived_contract_body["version"] != 3
                        or any(options[field] != archived[field] for field in ("target", "judge_model", "policy"))):
                    raise ContractError("INCOMPATIBLE_BASELINE_JUDGE_ARCHIVE", "Baseline archive requirements differ")
                archive = {"pipeline_id": source_id, "contract_sha256": archived_contract["sha256"]}
                if saved_archive and archive != saved_archive:
                    raise ContractError("BASELINE_JUDGE_ARCHIVE_CHANGED", "Resume with the saved baseline archive")
                if not saved_archive:
                    schedule.write(archive_path, archive)
                pipeline.baseline_judge_archive = (source, archived_contract["sha256"])
            status, reason, code = orchestrator.run(pipeline, package, requests, config["workspace_root"],
                                                    batch_id=options["batch_id"], repair_id=options["repair_id"])
            for request in requests:
                verify_request(request)
            if register_package(root, args.target, target, options["release_id"]).metadata_sha256 != package.metadata_sha256:
                raise ContractError("SOURCE_CHANGED", "Source metadata changed during QA")
        except orchestrator.PendingApproval as error:
            status, reason, code = "AWAITING_APPROVAL", str(error), 1
        except LaunchBlocked as error:
            status, reason, code = "BLOCKED", str(error), 1
        except KeyboardInterrupt:
            status, reason, code = "INTERRUPTED", "EXECUTION_INTERRUPTED", 130
        except (OSError, ValueError, KeyError, TypeError, IndexError, yaml.YAMLError) as error:
            status, reason, code = "ERROR", getattr(error, "code", type(error).__name__), 2
        pipeline.failed_stage(status)
        path, code = pipeline.finish(status, reason, code)
    print(path)
    print(path.with_name("report.md"))
    return code


def validate_pipeline_options(parser, args):
    forbidden = (args.run_id, args.test_id, args.artifact_root, args.previous_evaluation, args.evaluation_id,
                 args.analysis_id, args.freeze_plan, args.judge_fixture, args.schedule, args.starts_at,
                 args.every_seconds, args.slot, args.spending_mode, args.max_tokens, args.max_cost_microusd,
                 args.max_seconds)
    if any(value is not None for value in forbidden):
        parser.error("Invalid option for --mode pipeline")
    if args.reuse_baseline_judges_from and not args.resume_pipeline:
        parser.error("--reuse-baseline-judges-from requires --resume-pipeline")
    if bool(args.plan) != bool(args.plan_id) or (args.plan and args.plan_spec) or (args.dataset and not args.plan_spec):
        parser.error("Use --plan with --plan-id, or use --plan-spec with an optional --dataset")
    if args.resume_pipeline:
        if any((args.evaluate_only, args.regression_only, args.no_repair, args.judge_model, args.repair_model,
                args.batch_id, args.repair_id, args.release_id, args.fixture_response, args.regression_dataset,
                args.skill, args.preserved_regression, args.windows_profile, args.approved_cli_version,
                args.candidate_path, args.candidate_sha256, args.priority_case)):
            parser.error("Resume reuses saved options and accepts approval inputs only if absent")
        return
    if not valid_model(args.judge_model):
        parser.error("--mode pipeline requires --judge-model")
    if any((args.preserved_regression, args.windows_profile, args.approved_cli_version,
            args.candidate_path, args.candidate_sha256, args.priority_case, args.regression_stage,
            args.retry_rejected_judge, args.execution_contract)) and not args.regression_only:
        parser.error("Regression execution options require --regression-only")
    if args.approved_cli_version and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.approved_cli_version):
        parser.error("--approved-cli-version requires a numeric CLI version")
    if args.candidate_path:
        if (not re.fullmatch(r"[a-f0-9]{64}", args.candidate_sha256 or "") or not args.priority_case
                or len(set(args.priority_case)) != len(args.priority_case) or args.repair_id):
            parser.error("A local candidate requires its manifest SHA-256 and unique priority cases")
    elif args.candidate_sha256 or args.priority_case or args.regression_stage:
        parser.error("Local candidate options require --candidate-path")
    alternate = args.evaluate_only or args.regression_only
    if alternate and (not args.plan or args.no_repair or args.repair_model or args.fixture_response):
        parser.error("Evaluation and regression modes require a frozen plan and accept no draft or repair options")
    if bool(args.batch_id) != args.evaluate_only or bool(args.repair_id or args.candidate_path) != args.regression_only:
        parser.error("--evaluate-only requires --batch-id and --regression-only requires a candidate")
    if not alternate and (not (args.plan or args.plan_spec or args.fixture_response) or
                          (bool(args.repair_model) == args.no_repair) or
                          (args.repair_model and not valid_model(args.repair_model))):
        parser.error("Full QA requires plan, approval spec or draft input, and either --repair-model or --no-repair")
    if (args.skill or args.regression_dataset) and not args.fixture_response:
        parser.error("--skill and --regression-dataset require --fixture-response")


def main() -> int:
    parser = argparse.ArgumentParser(description="Register, draft, execute, evaluate or repair Plugin QA.")
    parser.add_argument("--target", required=True, help="Target configuration ID")
    schedule_modes = ("schedule-register", "schedule-start", "schedule-run", "schedule-stop", "resume")
    parser.add_argument("--mode", required=True,
                        choices=("smoke", "register", "draft", "evaluate", "rules", "unified", "analyze", "repair",
                                 "regression", "auto-repair", "pipeline",
                                 *schedule_modes))
    parser.add_argument("--run-id", help="Preserved runtime attempt for --mode rules")
    parser.add_argument("--test-id", help="Dataset case for --mode rules")
    parser.add_argument("--artifact-root", help="Project-relative preserved evidence root for --mode rules")
    parser.add_argument("--batch-id", help="Preserved approved-plan batch to evaluate")
    parser.add_argument("--judge-model", help="Approved OpenAI evaluator model ID")
    parser.add_argument("--judge-fixture", type=Path, help="Local evaluation fixture with responses keyed by run ID")
    parser.add_argument("--previous-evaluation", help="Link a new evaluation to a previous evaluation ID")
    parser.add_argument("--evaluation-id", help="Preserved unified evaluation for --mode analyze")
    parser.add_argument("--analysis-id", help="Preserved STEP 8.1 analysis for --mode repair")
    parser.add_argument("--repair-model", help="OpenAI model ID for a tool-free repair proposal")
    parser.add_argument("--repair-id", help="Applied STEP 8.2 candidate for --mode regression")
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
    parser.add_argument("--schedule", help="Name of a target's local schedule")
    parser.add_argument("--starts-at", help="First scheduled occurrence as an ISO 8601 timestamp with offset")
    parser.add_argument("--every-seconds", type=int, help="Interval between scheduled occurrences")
    parser.add_argument("--slot", type=int, help="Zero-based occurrence number for schedule-run or resume")
    parser.add_argument("--spending-mode", choices=("strict", "observed"), help="Token and cost admission mode")
    parser.add_argument("--max-tokens", type=int, help="Shared Runtime and Judge token limit")
    parser.add_argument("--max-cost-microusd", type=int, help="Shared cost limit in millionths of a US dollar")
    parser.add_argument("--max-seconds", type=int, help="Overall Auto Repair deadline in seconds")
    pipeline_mode = parser.add_mutually_exclusive_group()
    pipeline_mode.add_argument("--evaluate-only", action="store_true", help="Evaluate a preserved pipeline-compatible batch")
    pipeline_mode.add_argument("--regression-only", action="store_true", help="Verify an existing isolated candidate")
    pipeline_mode.add_argument("--resume-pipeline", metavar="PIPELINE_ID", help="Resume a preserved pipeline run")
    parser.add_argument("--no-repair", action="store_true", help="Stop full QA after failure analysis")
    parser.add_argument("--preserved-regression", type=Path,
                        help="Import compatible slots from a preserved paired regression.json")
    parser.add_argument("--windows-profile", choices=("elevated", "mxc"), help="Regression execution profile")
    parser.add_argument("--approved-cli-version", help="CLI version bound by the existing approved plan")
    parser.add_argument("--candidate-path", help="Project-relative directory under workspace/candidates")
    parser.add_argument("--candidate-sha256", help="SHA-256 of the local candidate's file manifest")
    parser.add_argument("--priority-case", action="append", help="Frozen candidate case to verify first")
    parser.add_argument("--regression-stage", choices=("plan", "runtime-probe", "priority", "full"),
                        help="Local-candidate execution stage (default: plan)")
    parser.add_argument("--execution-contract", type=Path, help="Bind a versioned regression evidence contract")
    parser.add_argument("--retry-rejected-judge", nargs="?", const=2, type=int,
                        choices=range(2, schedule.MAX_JUDGE_ATTEMPTS + 1), metavar="TOTAL_ATTEMPTS",
                        help="After recovery, set the total attempt limit for confirmed Judge 429s (default: 2)")
    parser.add_argument("--reuse-baseline-judges-from", metavar="PIPELINE_ID",
                        help="Reuse matching baseline Judge receipts from a saved v3 regression")
    args = parser.parse_args()
    if args.mode == "pipeline":
        validate_pipeline_options(parser, args)
        try:
            return pipeline_command(args)
        except KeyboardInterrupt:
            return 130
        except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
            message = redact(str(error).encode(), os.environ.get("CODEX_API_KEY")).decode()
            parser.exit(2, f"qa error: {message}\n")
    if any((args.evaluate_only, args.regression_only, args.resume_pipeline, args.no_repair, args.preserved_regression,
            args.windows_profile, args.approved_cli_version, args.candidate_path, args.candidate_sha256,
            args.priority_case, args.regression_stage, args.retry_rejected_judge, args.reuse_baseline_judges_from)):
        parser.error("Pipeline options require --mode pipeline")
    schedule_options = (args.schedule, args.starts_at, args.every_seconds, args.slot, args.spending_mode,
                        args.max_tokens, args.max_cost_microusd)
    if args.mode in schedule_modes:
        if not args.schedule:
            parser.error("Scheduled modes require --schedule")
        if any(value is not None for value in (
            args.run_id, args.test_id, args.artifact_root, args.batch_id, args.judge_fixture,
            args.previous_evaluation, args.evaluation_id, args.analysis_id, args.repair_model, args.repair_id,
            args.release_id, args.dataset, args.skill, args.fixture_response,
            args.regression_dataset, args.freeze_plan, args.plan_spec, args.max_seconds,
        )):
            parser.error("Invalid option for scheduled modes")
        registration_options = (args.plan, args.plan_id, args.judge_model, args.starts_at, args.every_seconds,
                                args.spending_mode, args.max_tokens, args.max_cost_microusd)
        if args.mode == "schedule-register":
            if not (args.plan and args.plan_id and args.starts_at and args.every_seconds) or args.slot is not None:
                parser.error("Registration requires --plan, --plan-id, --starts-at and --every-seconds")
        elif any(value is not None for value in registration_options):
            parser.error("Plan, schedule timing, judge and spending options require schedule-register")
        if args.mode == "resume" and args.slot is None:
            parser.error("Resume requires the explicit --slot")
        if args.slot is not None and args.mode not in ("resume", "schedule-run"):
            parser.error("--slot requires resume or schedule-run")
        try:
            return scheduled_command(args)
        except KeyboardInterrupt:
            return 130
        except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
            message = redact(str(error).encode(), os.environ.get("CODEX_API_KEY")).decode()
            parser.exit(2, f"qa error: {message}\n")
    elif (any(value is not None for value in schedule_options[:4]) or
          args.mode != "auto-repair" and any(value is not None for value in schedule_options[4:])):
        parser.error("Scheduling options require a scheduled mode")
    if args.mode != "auto-repair" and args.max_seconds is not None:
        parser.error("--max-seconds requires --mode auto-repair")
    draft_options = (args.skill, args.fixture_response, args.regression_dataset)
    plan_options = (args.dataset, args.freeze_plan, args.plan, args.plan_spec, args.plan_id)
    judge_options = (args.batch_id, args.judge_model, args.judge_fixture, args.previous_evaluation)
    if args.mode == "analyze":
        if not (args.evaluation_id and args.plan and args.plan_id) or any(
            value is not None for value in (args.dataset, args.freeze_plan, args.plan_spec, args.release_id)
        ):
            parser.error("--mode analyze requires --evaluation-id, --plan and --plan-id")
    elif args.evaluation_id is not None:
        parser.error("--evaluation-id requires --mode analyze")
    if args.mode == "repair":
        if not (args.analysis_id and args.plan and args.plan_id and args.repair_model) or any(
            value is not None for value in (args.dataset, args.freeze_plan, args.plan_spec, args.release_id)
        ):
            parser.error("--mode repair requires --analysis-id, --plan, --plan-id and --repair-model")
    elif args.analysis_id is not None or (args.repair_model is not None and args.mode != "auto-repair"):
        parser.error("--analysis-id requires --mode repair and --repair-model requires a repair mode")
    if args.mode == "auto-repair":
        if not (args.plan and args.plan_id and args.repair_model and args.judge_model) or any(
            value is not None for value in (args.dataset, args.freeze_plan, args.plan_spec, args.release_id,
                                            args.batch_id, args.judge_fixture, args.previous_evaluation)
        ):
            parser.error("--mode auto-repair requires --plan, --plan-id, --repair-model and --judge-model")
        if args.max_seconds is not None and args.max_seconds <= 0:
            parser.error("--max-seconds must be positive")
    if args.mode == "regression":
        if not (args.repair_id and args.plan and args.plan_id and args.judge_model) or any(
            value is not None for value in (args.dataset, args.freeze_plan, args.plan_spec, args.release_id,
                                            args.batch_id, args.judge_fixture, args.previous_evaluation)
        ):
            parser.error("--mode regression requires --repair-id, --plan, --plan-id and --judge-model")
    elif args.repair_id is not None:
        parser.error("--repair-id requires --mode regression")
    if args.mode == "rules":
        if not args.run_id or not args.test_id or any(plan_options[1:]) or args.release_id:
            parser.error("--mode rules requires --run-id and --test-id and accepts no plan or release options")
    elif any(value is not None for value in (args.run_id, args.test_id, args.artifact_root)):
        parser.error("--run-id, --test-id and --artifact-root require --mode rules")
    if args.mode in ("evaluate", "unified"):
        if (not args.plan or not args.plan_id or not args.batch_id
                or bool(args.judge_model) == bool(args.judge_fixture)
                or args.release_id or args.dataset or args.plan_spec):
            parser.error(f"--mode {args.mode} requires --plan, --plan-id, --batch-id and one judge adapter")
    elif args.mode not in ("regression", "auto-repair") and any(value is not None for value in judge_options):
        parser.error("Evaluation options require --mode evaluate, --mode unified, --mode regression or --mode auto-repair")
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
        if args.mode in ("auto-repair", "regression"):
            config = yaml_mapping(ROOT / "config/qa-config.yaml")
            target = load_target(args.target, ROOT)

            def prepare_baseline():
                requests = prepare_plan(args.target, args.plan, args.plan_id, ROOT)
                package = register_package(ROOT, args.target, target)
                return requests, package

            if args.mode == "auto-repair":
                spending = SpendingLimits.load({
                    "mode": args.spending_mode or "observed",
                    "max_tokens": 300_000 if args.max_tokens is None else args.max_tokens,
                    "max_cost_microusd": args.max_cost_microusd,
                })
                path, code = run_auto_repair(
                    ROOT, metadata_directory(ROOT, "auto-repair"), config["workspace_root"], args.target, target,
                    prepare_baseline, args.repair_model, args.judge_model, spending, args.max_seconds or 1800,
                )
            else:
                path, code = run_regression(ROOT, metadata_directory(ROOT, "regression"), config["workspace_root"],
                                            args.target, args.repair_id, args.judge_model, prepare_baseline)
            print(path)
            return code
        if args.mode == "repair":
            config = yaml_mapping(ROOT / "config/qa-config.yaml")
            target = load_target(args.target, ROOT)
            path, code = repair_candidate(ROOT, metadata_directory(ROOT, "repair"), config["workspace_root"],
                                          args.target, target, args.analysis_id, args.plan, args.plan_id,
                                          args.repair_model)
            print(path)
            return code
        if args.mode == "analyze":
            path, code = analyze_evaluation(ROOT, metadata_directory(ROOT, "analysis"), args.target,
                                            args.evaluation_id, args.plan, args.plan_id)
            print(path)
            return code
        if args.mode == "rules":
            path, verdict = replay_rules(args.target, args.run_id, args.test_id, args.dataset, args.artifact_root)
            print(f"{args.run_id} {verdict}")
            print(path)
            return 2 if verdict == "ERROR" else 0 if verdict == "PASS" else 1
        if args.mode in ("evaluate", "unified"):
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
                args.previous_evaluation, combine=args.mode == "unified",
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


def scheduled_command(args):
    directory = schedule.location(ROOT, args.target, args.schedule)
    if args.mode == "schedule-register":
        spending = SpendingLimits.load({"mode": args.spending_mode or "strict", "max_tokens": args.max_tokens,
                                        "max_cost_microusd": args.max_cost_microusd})
        requests = prepare_plan(args.target, args.plan, args.plan_id)
        print(schedule.register(directory, args.target, args.plan, args.plan_id, requests,
                                args.starts_at, args.every_seconds, args.judge_model, spending))
        return 0
    if args.mode == "schedule-stop":
        print(schedule.stop(directory))
        return 0
    definition = schedule.read(directory / "schedule.json")
    if args.mode == "schedule-start":
        return schedule.serve(ROOT, directory, definition, prepare_plan)
    slot = args.slot if args.slot is not None else schedule.due(definition)
    path, code = schedule.execute(ROOT, directory, definition, slot, prepare_plan, resume=args.mode == "resume")
    print(path)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
