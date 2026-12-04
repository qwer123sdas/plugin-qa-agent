from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

import yaml

from runners.codex_runner import RunRequest, file_manifest, run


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


def load_smoke(path: Path) -> dict:
    rows = path.read_text(encoding="utf-8").splitlines()
    if len(rows) != 1:
        raise ValueError("Smoke mode requires exactly one JSONL record")
    case = json.loads(rows[0])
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
    return case


def prepare(target_id: str, root: Path = ROOT) -> RunRequest:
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
    metadata = json.loads(inside(root, target["source_metadata"]).read_text(encoding="utf-8-sig"))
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
    case = load_smoke(inside(root, target["smoke_dataset"]))
    source_hash = hashlib.sha256(json.dumps(actual, sort_keys=True).encode("utf-8")).hexdigest()
    return RunRequest(
        project_root=root, artifact_root=inside(root, config["artifact_root"]),
        executable=config["codex_executable"], verified_version=config["verified_cli_version"],
        timeout_seconds=timeout, sandbox_mode=config["sandbox_mode"], target_id=target_id,
        test_id=case["test_id"], skill_name=skill_name, skill_copy=skill_copy,
        skill_manifest=entry_files, source_hash=source_hash,
        prompt=f"${skill_name}\n\n{case['input']}",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one Codex Runtime smoke case.")
    parser.add_argument("--target", required=True, help="Target configuration ID")
    parser.add_argument("--mode", required=True, choices=("smoke",))
    args = parser.parse_args()
    try:
        request = prepare(args.target)
        result = run(request)
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        parser.exit(2, f"qa error: {error}\n")
    print(f"{result.run_id} {result.status}\n{result.metadata_path}")
    return 0 if result.status == "exited_zero" else 1


if __name__ == "__main__":
    raise SystemExit(main())
