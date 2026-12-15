"""Seal a V2 plan from controller-approved inputs, independent of host proposals."""

from pathlib import PurePosixPath
import stat

from runners.contracts import Requirement, identifier, register, require_fields, strict_json, validate_binding, version
from runners.integrity import checked_path, file_manifest, json_sha256, sha256

from v2.contracts import require, timestamp
from v2.state import encoded


def verify_plan(request, _submission, attempts, artifacts):
    from v2.core import VerifiedOutcome

    require(not attempts, "UNVERIFIED_OUTCOME")
    inputs = request["inputs"]
    inventory = artifacts.read_json(inputs["registration_ref"])
    spec = artifacts.read_json(inputs["approved_spec_ref"])
    dataset = artifacts.read(inputs["dataset_ref"])
    profile = artifacts.read_json(inputs["runtime_profile_ref"])
    target = request["scope"]["target_id"]
    require(inventory["target_id"] == target, "BINDING_CHANGED")
    require_fields(profile, ("schema_version", "runtime_root_id", "execution_plan_ref"))
    version(profile["schema_version"])
    require(profile["runtime_root_id"] in artifacts.roots and profile["runtime_root_id"] != "v2-artifacts",
            "REFERENCE_MISMATCH")
    execution = artifacts.read_json(profile["execution_plan_ref"])
    require(execution["target_id"] == target and execution["source_sha256"] == inventory["manifest_sha256"]
            and execution["source_metadata_sha256"] == inventory["metadata_sha256"], "PLAN_CHANGED")
    require_fields(spec, ("schema_version", "approved_at", "requirements", "cases"))
    version(spec["schema_version"])
    timestamp(spec["approved_at"])
    require(all(isinstance(spec[key], list) and spec[key] for key in ("requirements", "cases")), "EVIDENCE_UNAVAILABLE")
    roots = {ref["root_id"] for ref in (inputs["approved_spec_ref"], inputs["dataset_ref"])} - {"v2-artifacts"}
    require(len(roots) == 1, "REFERENCE_MISMATCH", "Bind approved plan material to its read-only project root")
    root_id, = roots
    prefix = PurePosixPath(inventory["source"])
    manifest = {str(prefix / entry["path"]): (entry["size_bytes"], entry["sha256"]) for entry in inventory["files"]}
    original = checked_path(artifacts.roots[root_id], str(prefix), stat.S_ISDIR)
    require({str(prefix / path): info for path, info in file_manifest(original).items()} == manifest, "EVIDENCE_CHANGED")
    skills = {row["skill_id"] for row in inventory["skills"]}
    requirements = {}
    for record in spec["requirements"]:
        require(isinstance(record, dict) and record.get("skill_id") in skills, "BINDING_CHANGED")
        item = Requirement.load(record, artifacts.roots[root_id], manifest, record["skill_id"])
        register(requirements, item.requirement_id, item)
    bindings = {}
    for binding in spec["cases"]:
        require_fields(binding, ("test_id", "requirement_ids", "kind", "assertions"))
        register(bindings, identifier(binding["test_id"]), binding)
    cases, ids, assertions, covered = [], set(), {}, set()
    for number, line in enumerate(dataset.splitlines(), 1):
        if not line.strip():
            continue
        row = strict_json(line)
        require(isinstance(row, dict) and {"test_id", "input", "expected"} <= row.keys(), "INVALID_FIELDS")
        test_id = identifier(row["test_id"])
        require(test_id in bindings and test_id not in ids, "BINDING_CHANGED")
        require(isinstance(row["input"], str) and row["input"].strip() and isinstance(row["expected"], dict), "INVALID_FIELDS")
        bound_ids, rows = validate_binding(bindings[test_id], row["expected"], requirements, assertions)
        ids.add(test_id)
        covered.update(r["requirement_id"] for r in rows)
        cases.append({"test_id": test_id, "dataset_line": number, "kind": bindings[test_id]["kind"],
                      "requirement_ids": bound_ids, "assertions": rows, "input_sha256": sha256(row["input"].encode()),
                      "expected_sha256": json_sha256(row["expected"]), "rubric_sha256": json_sha256(rows)})
    require(ids == bindings.keys(), "BINDING_CHANGED")
    executable_cases = {item["test_id"]: item for item in execution["cases"]}
    executable_requirements = {item["requirement_id"]: item for item in execution["spec"]["requirements"]}
    require(all(executable_requirements.get(r["requirement_id"]) == r for r in spec["requirements"]), "PLAN_CHANGED")
    for case in cases:
        prior = executable_cases.get(case["test_id"])
        require(prior is not None and all(prior[key] == case[key] for key in (
            "input_sha256", "expected_sha256", "rubric_sha256", "assertions", "kind", "requirement_ids",
        )), "PLAN_CHANGED")
    require(all(r.level == "should" or key in covered for key, r in requirements.items()), "REQUIRED_COVERAGE_GAP")
    body = {"schema_version": 1, "target_id": target, "frozen_inputs": inputs, "spec": spec, "cases": cases,
            "source_sha256": inventory["manifest_sha256"], "source_metadata_sha256": inventory["metadata_sha256"]}
    ref = artifacts.capture("plan", encoded(body | {"plan_id": "plan-" + json_sha256(body)}).encode())
    return VerifiedOutcome("PLAN_FROZEN", {
        **{k: request[k] for k in ("schema_version", "task_id", "command_id", "command_revision", "binding_sha256")},
        "revision": 1, "recorded_at": request["requested_at"], "status": "COMPLETED",
        "decision": {"code": "PLAN_FROZEN"}, "outputs": {"plan_ref": ref}, "evidence_refs": list(inputs.values()),
        "attempt_refs": [], "child_task_ids": [], "usage": {"tokens": 0, "cost_microusd": 0},
    })
