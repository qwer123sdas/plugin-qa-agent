from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import re

import yaml

from runners.batch import run_batch
from runners.codex_runner import RunRequest, file_manifest, redact
from runners.integrity import PreparedInputs, json_sha256, read_regular, sha256


ROOT = Path(__file__).resolve().parent
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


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
    if retry.get("on", []) not in ([], ["timeout"]) or (maximum > 1 and retry.get("on") != ["timeout"]):
        raise ValueError("Retry attempts beyond the first require retry.on=['timeout']")
    if "skip_reason" in case and (not isinstance(case["skip_reason"], str) or not case["skip_reason"].strip()):
        raise ValueError("skip_reason must contain a reason")
    for key in ("response_contains", "response_excludes"):
        values = expected.get(key, [])
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError(f"{key} must contain nonempty strings")


def names(mapping, key, pattern):
    values = mapping.get(key, [])
    if (not isinstance(values, list)
            or any(not isinstance(value, str) or not re.fullmatch(pattern, value) for value in values)
            or len(values) != len(set(values))):
        raise ValueError(f"{key} must contain unique names matching {pattern}")
    return values


def load_cases(path: Path, data: bytes | None = None) -> list[dict]:
    cases = []
    seen = set()
    data = read_regular(path) if data is None else data
    for number, line in enumerate(io.StringIO(data.decode("utf-8"), newline=None), start=1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
            validate_case(case)
            if case["test_id"] in seen:
                raise ValueError(f"Duplicate test ID: {case['test_id']}")
        except ValueError as error:
            raise ValueError(f"{path.name}, line {number}: {error}") from error
        cases.append(case)
        seen.add(case["test_id"])
    if not cases:
        raise ValueError("Smoke mode requires at least one JSONL record")
    return cases


def prepare_cases(target_id: str, root: Path = ROOT, dataset: str | None = None) -> list[RunRequest]:
    if not IDENTIFIER.fullmatch(target_id):
        raise ValueError("Invalid target ID")
    target_path = root / "targets" / f"{target_id}.yaml"
    if not target_path.is_file():
        raise ValueError(f"Unknown target: {target_id}")
    config = yaml_mapping(root / "config/qa-config.yaml")
    target = yaml_mapping(target_path)
    if config.get("runtime_engine") != "codex-cli" or config.get("sandbox_mode") != "read-only":
        raise ValueError("The runner requires Codex CLI and read-only sandbox")
    if config.get("auto_repair_max_iterations") != 3 or config.get("auto_publish") is not False:
        raise ValueError("Invalid future-phase constraints")
    for setting in ("codex_executable", "verified_cli_version"):
        if not isinstance(config.get(setting), str) or not config[setting].strip():
            raise ValueError(f"Invalid runtime setting: {setting}")
    timeout = config.get("timeout_seconds")
    if type(timeout) is not int or timeout <= 0:
        raise ValueError("timeout_seconds must be a positive integer")
    if target.get("target_id") != target_id:
        raise ValueError("Target ID does not match its configuration filename")
    skill_name = target["skill_name"]
    if not isinstance(skill_name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", skill_name):
        raise ValueError("Invalid Skill name")
    if target.get("invocation") != {"mode": "explicit_skill", "method": "codex_dollar_mention"}:
        raise ValueError("Unsupported explicit Skill invocation configuration")

    source = inside(root, target["original_source"])
    metadata_path = inside(root, target["source_metadata"])
    metadata_bytes = read_regular(metadata_path)
    metadata = json.loads(metadata_bytes.decode("utf-8-sig"))
    if metadata["plugin"]["name"] != target_id or inside(root, metadata["source"]["package_path"]) != source:
        raise ValueError("Source metadata does not match target configuration")
    verification = metadata["verification"]
    if verification["hash_algorithm"] != "SHA-256" or verification["matches_registered_release"] is not True:
        raise ValueError("Source metadata does not identify a verified SHA-256 snapshot")
    expected = {item["path"]: (item["size_bytes"], item["sha256"]) for item in metadata["files"]}
    if len(expected) != len(metadata["files"]):
        raise ValueError("Duplicate source manifest entries")
    actual = file_manifest(source)
    require_manifest(actual, expected, "Original package")
    entry = inside(source, verification["skill_entry_point"])
    if entry.name != "SKILL.md" or entry.parent.name != skill_name or not entry.is_file():
        raise ValueError("Source entry point does not match the configured Skill")
    prefix = entry.parent.relative_to(source).as_posix() + "/"
    entry_files = {key.removeprefix(prefix): value for key, value in actual.items() if key.startswith(prefix)}
    for reference in verification["declared_reference_documents"]:
        reference_path = inside(source, reference)
        if not reference_path.is_file() or not reference_path.is_relative_to(entry.parent):
            raise ValueError("Declared references must be shipped inside the runtime Skill tree")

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
    for case in cases:
        if case.get("target_id", target_id) != target_id or case.get("skill_name", skill_name) != skill_name:
            raise ValueError(f"Case {case['test_id']} does not match the selected target and Skill")
    if not isinstance(metadata["plugin"]["version"], str) or not metadata["plugin"]["version"]:
        raise ValueError("Missing Plugin version")
    source_hash = json_sha256(actual)
    metadata_sha256 = sha256(metadata_bytes)
    dataset_sha256 = sha256(dataset_bytes)
    return [RunRequest(
        project_root=root, artifact_root=inside(root, config["artifact_root"]),
        executable=config["codex_executable"], verified_version=config["verified_cli_version"],
        timeout_seconds=case.get("timeout_seconds", timeout), sandbox_mode=config["sandbox_mode"], target_id=target_id,
        test_id=case["test_id"], skill_name=skill_name, skill_copy=skill_copy,
        skill_manifest=entry_files, source_hash=source_hash,
        prompt=f"${skill_name}\n\n{case['input']}",
        plugin_name=metadata["plugin"]["display_name"], plugin_version=metadata["plugin"]["version"],
        source_root=source, invocation_mode=case["invocation"],
        prepared_inputs=PreparedInputs(
            expected, metadata_path, metadata_sha256, dataset_path, dataset_sha256,
            sha256(case["input"].encode("utf-8")), json_sha256(case["expected"]),
        ),
        required_tools=tuple(case.get("required_tools", ())),
        optional_tools=tuple(case.get("optional_tools", ())),
        response_contains=tuple(case["expected"].get("response_contains", ())),
        response_excludes=tuple(case["expected"].get("response_excludes", ())),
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a Codex Runtime smoke dataset.")
    parser.add_argument("--target", required=True, help="Target configuration ID")
    parser.add_argument("--mode", required=True, choices=("smoke",))
    parser.add_argument("--dataset", help="Override the smoke JSONL with a project path under datasets/")
    args = parser.parse_args()
    try:
        requests = prepare_cases(args.target, dataset=args.dataset)
        report, path = run_batch(requests)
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
