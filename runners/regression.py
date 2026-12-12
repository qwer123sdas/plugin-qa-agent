"""Run paired Codex Runtime QA against a frozen STEP 7 plan and a STEP 8.2 candidate."""

from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime, timezone
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
import uuid

from .batch import run_batch
from .candidate_repair import candidate_parent, parent_binding, plan_repairs, replay_analysis
from .codex_runner import publish_run_json
from .contracts import ContractError, PlanRef, SCHEMA_VERSION, plan_bytes, plan_id, runtime_digest, strict_json, version
from .historical import EvidenceRef
from .integrity import RunIntegrity, checked_path, file_manifest, json_sha256, read_regular, sha256, verdict
from .judge_adapter import openai_judge
from .judge_rubric import QUALITY_RUBRIC
from .recovery import LaunchBlocked
from .semantic import artifact_id, index_ref, run_evaluation, secret_present, valid_model


ROUNDS = 2
JUDGMENTS_PER_RESPONSE = 2
POLICY_VERSION = 1
SIDES = ("baseline", "candidate")
CRITERIA_FIELDS = ("decision_policy_version", "rubric_version", "quality_rubric_sha256", "prompt_version",
                   "prompt_sha256", "output_schema_sha256", "adapter", "requested_model", "judge_settings")


def require(condition, code):
    if not condition:
        raise ContractError(code, "Regression verification could not establish the required evidence")


def capture(artifacts, identity, kind, filename):
    ref, raw = EvidenceRef.capture(artifacts, identity, kind, f"metadata/{identity}/{filename}")
    return asdict(ref), strict_json(raw)


def prepare_candidate(root, directory, workspace, repair_id, package, baseline, report, parent=None):
    artifacts = directory.parent.parent
    repair_ref, repair = capture(artifacts, repair_id, "repair", "repair.json")
    report["repair"] = repair_ref
    version(repair["schema_version"])
    base = baseline[0]
    previous = parent[0] if parent else base
    frozen = previous.plan_ref.read()
    expected_baseline = {
        "plugin_version": base.plugin_version, "release_id": package.inventory["release_id"],
        "source_sha256": base.source_hash, "source_metadata_sha256": package.metadata_sha256,
    }
    require((repair["status"], repair["repair_id"], repair["target_id"], repair["scope"],
             repair["plan_ref"], repair["baseline"]) == (
                 "APPLIED", repair_id, base.target_id, "codex-runtime", previous.plan_ref.record(), expected_baseline),
            "REPAIR_MISMATCH")
    require(repair.get("parent") == (parent_binding(previous) if parent else None), "PARENT_MISMATCH")
    parent_package = candidate_parent(package, previous) if parent else package
    analysis_ref, history = replay_analysis(root, artifacts, repair["analysis_id"], base.target_id,
                                           previous.plan_ref.path, previous.plan_ref.plan_id)
    require(asdict(analysis_ref) == repair["analysis"], "ANALYSIS_MISMATCH")
    require(json_sha256(repair["planned_changes"]) ==
            json_sha256(plan_repairs(root, package, history, parent=parent_package)),
            "REPAIR_CHANGE_SET_MISMATCH")
    allowed = {entry["path"] for entry in repair["planned_changes"]}

    candidate_path = f"{workspace}/candidates/{repair_id}"
    require(repair["candidate_path"] == candidate_path and repair["planned_candidate_path"] == candidate_path,
            "CANDIDATE_PATH_MISMATCH")
    source = checked_path(root, candidate_path, stat.S_ISDIR)
    manifest = file_manifest(source)
    before = parent_package.manifest
    changes = [{"path": name, "before_sha256": None, "after_sha256": manifest[name][1],
                "size_bytes": manifest[name][0]} for name in sorted(manifest.keys() - before.keys())]
    require(allowed == {entry["path"] for entry in changes} and changes == repair["changes"]
            and all(manifest.get(name) == entry for name, entry in before.items())
            and (json_sha256(before), json_sha256(manifest)) == (repair["before_sha256"], repair["after_sha256"]),
            "CANDIDATE_MANIFEST_MISMATCH")
    diff, _ = EvidenceRef.capture(artifacts, repair_id, "diff", f"metadata/{repair_id}/changes.diff")
    require(repair["diff"] == {"path": "changes.diff", "sha256": diff.sha256}, "CANDIDATE_DIFF_MISMATCH")
    suffix = "." if "+" in previous.plugin_version else "+"
    candidate_version = previous.plugin_version + suffix + repair_id
    require(candidate_version == repair["candidate_version"], "CANDIDATE_VERSION_MISMATCH")
    entry = next(item["entry_point"]["path"] for item in package.inventory["skills"]
                 if item["skill_id"] == base.skill_name)
    prefix = entry.removesuffix("SKILL.md")
    skill = source.joinpath(*entry.split("/")[:-1])
    skill_manifest = {name.removeprefix(prefix): item for name, item in manifest.items() if name.startswith(prefix)}
    source_hash = json_sha256(manifest)
    requests = [replace(request, source_root=source, source_hash=source_hash, plugin_version=candidate_version,
                        skill_copy=skill, skill_manifest=skill_manifest,
                        prepared_inputs=replace(request.prepared_inputs, source_manifest=manifest))
                for request in baseline]
    # The approved plan remains intact. This execution plan only rebinds release identity and Skill bytes.
    requests, ref = bind_execution_plan(directory / "candidate-plan.json", frozen, requests)
    report.update(baseline={**expected_baseline, "plan_ref": base.plan_ref.record(), "analysis": asdict(analysis_ref),
                            "historical_evaluation": history["evaluation"]},
                  candidate={"plugin_version": candidate_version, "path": candidate_path, "source_sha256": source_hash,
                             "plan_ref": ref.record(), "changes": changes, "diff": asdict(diff)})
    if parent:
        report["parent"] = parent_binding(previous)
    return requests, frozen, history


def bind_execution_plan(path, frozen, requests):
    body = {**frozen, "source_sha256": requests[0].source_hash,
            "cases": [{**case, "runtime_sha256": runtime_digest(request)}
                      for case, request in zip(frozen["cases"], requests, strict=True)]}
    require(not secret_present(body), "PLAN_REDACTION_REQUIRED")
    raw = plan_bytes(body)
    if path.exists():
        require(read_regular(path) == raw, "CANDIDATE_PLAN_CHANGED")
    else:
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            output.write(raw)
        path.with_name(os.path.basename(output.name)).replace(path)
    ref = PlanRef(SCHEMA_VERSION, plan_id(body), path, sha256(raw))
    return [replace(request, plan_ref=ref) for request in requests], ref


def prepare_local_candidate(root, directory, workspace, package, baseline, local, report):
    source = checked_path(root, local["path"], stat.S_ISDIR)
    require(source.parent == checked_path(root, f"{workspace}/candidates", stat.S_ISDIR),
            "CANDIDATE_PATH_MISMATCH")
    manifest = file_manifest(source)
    digest = json_sha256(manifest)
    require(digest == local["sha256"] and digest != baseline[0].source_hash, "CANDIDATE_MANIFEST_MISMATCH")
    entry = next(item["entry_point"]["path"] for item in package.inventory["skills"]
                 if item["skill_id"] == baseline[0].skill_name)
    skill = checked_path(source, entry, stat.S_ISREG).parent
    skill_manifest = file_manifest(skill)
    requests = [replace(request, source_root=source, source_hash=digest, skill_copy=skill,
                        skill_manifest=skill_manifest, plugin_version=request.plugin_version + "+local." + digest,
                        prepared_inputs=replace(request.prepared_inputs, source_manifest=manifest))
                for request in baseline]
    changes = [{"path": name, "before": package.manifest.get(name), "after": manifest.get(name)}
               for name in sorted(package.manifest.keys() | manifest.keys())
               if package.manifest.get(name) != manifest.get(name)]
    report["candidate"] = {"path": local["path"], "source_sha256": digest, "changes": changes,
                           "plugin_version": requests[0].plugin_version}
    return requests


def run_side(root, directory, requests, model, side, checkpoint, *, control=None,
             repetitions=JUDGMENTS_PER_RESPONSE):
    artifacts = directory.parent.parent
    first = requests[0]
    batch_id = "batch-" + uuid.uuid4().hex
    side.update(batch_id=batch_id, evaluations=[])
    checkpoint()
    batch, _ = run_batch(requests, batch_id=batch_id, **({"control": control} if control else {}))
    side["batch"], _ = capture(artifacts, batch_id, "batch", "batch.json")
    side["runtime_exit_code"] = batch["exit_code"]
    checkpoint()
    if batch["exit_code"] == 130:
        raise KeyboardInterrupt
    if control:
        control.check_batch(batch)

    def judge(instructions, payload):
        if control:
            return control.model_call("judge", model, instructions, payload)
        return openai_judge(model, instructions, payload)

    sessions = []
    for _ in range(repetitions):
        evaluation_id = "evaluation-" + uuid.uuid4().hex
        evidence_dir = directory.parent / evaluation_id
        evidence_dir.mkdir()
        link = {"evaluation_id": evaluation_id}
        side["evaluations"].append(link)
        checkpoint()
        previous = sessions[-1]["evaluation_id"] if sessions else None
        _, code = run_evaluation(root, evidence_dir, first.target_id, first.plan_ref.path, first.plan_ref.plan_id,
                                 batch_id, model, "openai", judge, previous_id=previous, combine=True)
        link["report"], session = capture(artifacts, evaluation_id, "evaluation", "evaluation.json")
        sessions.append(session)
        link.update(exit_code=code, status=session["status"], verdict=session["batch_verdict"])
        checkpoint()
        if code == 130:
            raise KeyboardInterrupt
        if control:
            control.check_evaluation(session)
        require(session.get("batch", side["batch"]) == side["batch"], "BATCH_EVIDENCE_CHANGED")
    return sessions


def observations(artifacts, request, sessions, test_id):
    samples = []
    for session in sessions:
        case = next((case for case in session["cases"] if case["test_id"] == test_id), None)
        if case is None:
            samples.append({"verdict": "INCONCLUSIVE", "checks": [], "session_error": session.get("error")})
            continue
        final = case["attempts"][-1]
        semantic = final.get("semantic") or {}
        sample = {"run_id": final["run_id"], "verdict": final["verdict"], "runtime": final["runtime_verdict"],
                  "checks": final.get("checks", []), "judge_status": semantic.get("judge_status"),
                  "judge_model": semantic.get("observed_model"), "session_error": session.get("error")}
        samples.append(sample)
        if sample["runtime"] != "PASS":
            continue
        run_id = artifact_id(sample["run_id"])
        source_artifacts = Path(final["runtime_import"]["archive"]) if "runtime_import" in final else artifacts
        index = strict_json(EvidenceRef(**final["evidence_index"]).resolve(source_artifacts))
        _, raw = index_ref(index, run_id, "profile", f"metadata/{run_id}/run-profile.json", source_artifacts)
        profile = strict_json(raw)
        _, raw = index_ref(index, run_id, "integrity_before", f"metadata/{run_id}/integrity-before.json", source_artifacts)
        source = strict_json(raw)
        require(source["source_acquisition_sha256"] == source["project"]["source"]["sha256"] == request.source_hash,
                "EXECUTED_SOURCE_MISMATCH")
        sample["profile"] = {"settings_sha256": profile["settings_sha256"], **{
            key: index["result"].get(key) for key in ("observed_cli_version", "observed_model", "auth_mode")}}
        sample["response_sha256"] = semantic.get("evidence", {}).get("response", {}).get("sha256")
    return samples


def comparison_gap(samples):
    if any(sample.get("runtime") != "PASS" or sample.get("judge_status") != "COMPLETED"
           or sample.get("session_error") or not sample.get("response_sha256") for sample in samples):
        return "RUNTIME_OR_JUDGE_EVIDENCE_UNAVAILABLE"
    profiles = [sample["profile"] for sample in samples]
    if (any(any(not value or value == "NOT_OBSERVABLE" for value in profile.values()) for profile in profiles)
            or any(not valid_model(sample["judge_model"]) for sample in samples)):
        return "PROFILE_NOT_OBSERVABLE"
    if any(profile != profiles[0] for profile in profiles) or len({sample["judge_model"] for sample in samples}) != 1:
        return "PROFILE_MISMATCH"
    return None


def evaluate_case(test_id, kind, previous, rounds):
    all_samples = [sample for pair in rounds for side in SIDES for sample in pair[side]]
    candidates = [sample for pair in rounds for sample in pair["candidate"]]
    verdicts = {side: sorted({sample["verdict"] for pair in rounds for sample in pair[side]}) for side in SIDES}
    result = {"test_id": test_id, "kind": kind, "historical_verdict": previous,
              "rounds": rounds, "verdicts": verdicts, "changes": [], "comparison": "UNAVAILABLE",
              "newly_blocked": verdicts["baseline"] == ["PASS"] and "BLOCKED" in verdicts["candidate"]}
    # A required candidate failure blocks promotion even if a later sample passes or a comparison is unavailable.
    states = {sample["verdict"] for sample in candidates}
    status = next((state for state in ("FAIL", "BLOCKED", "ERROR") if state in states), "INCONCLUSIVE")
    result["status"] = status
    if len(rounds) != ROUNDS:
        result["comparison_reason"] = "REPETITIONS_INCOMPLETE"
        return result
    if gap := comparison_gap(all_samples):
        result["comparison_reason"] = gap
        return result
    groups = [pair[side] for pair in rounds for side in SIDES]
    if any(len(samples) != JUDGMENTS_PER_RESPONSE
           or len({(sample["run_id"], sample["response_sha256"]) for sample in samples}) != 1 for samples in groups):
        result["comparison_reason"] = "REPEATED_JUDGMENT_INPUT_MISMATCH"
        return result
    if len({samples[0]["run_id"] for samples in groups}) != len(groups):
        result["comparison_reason"] = "RUNTIME_ATTEMPT_REUSED"
        return result

    checks = [{side: [{(check["engine"], check["check_id"]): check for check in sample["checks"]
                       if check["engine"] != "runtime"} for sample in pair[side]] for side in SIDES}
              for pair in rounds]
    keys = sorted(set().union(*(sample for pair in checks for side in SIDES for sample in pair[side])))
    uncertain = False
    for engine, key in keys:
        criterion = (engine, key)
        rows = [{side: [sample.get(criterion, {}) for sample in pair[side]] for side in SIDES} for pair in checks]
        observations_by_round = [
            {side: [check.get("status", "UNOBSERVED") for check in pair[side]] for side in SIDES} for pair in rows
        ]
        votes = [pair[side] for pair in observations_by_round for side in SIDES]
        sides = [{pair[side][0] for pair in observations_by_round} for side in SIDES]
        if any(len(set(vote)) != 1 or "INCONCLUSIVE" in vote or "UNOBSERVED" in vote for vote in votes):
            change = "JUDGE_DISAGREEMENT" if any(
                check.get("reason") == "JUDGES_DISAGREE" for pair in rows for side in SIDES for check in pair[side]
            ) else "UNRESOLVED"
        elif any(len(side) != 1 for side in sides):
            change = "VARIATION_ACROSS_RUNS"
        elif sides == [{"PASS"}, {"FAIL"}]:
            change = "QUALITY_DEGRADATION" if engine == "semantic" and key in QUALITY_RUBRIC else "NEW_FAILURE"
        elif sides == [{"FAIL"}, {"PASS"}]:
            change = "IMPROVED"
        elif sides[0] != sides[1]:
            change = "UNRESOLVED"
        else:
            continue
        uncertain |= change in {"JUDGE_DISAGREEMENT", "VARIATION_ACROSS_RUNS", "UNRESOLVED"}
        result["changes"].append({"engine": engine, "check_id": key, "change": change,
                                  "votes": observations_by_round})

    degraded = any(change["change"] in {"NEW_FAILURE", "QUALITY_DEGRADATION"} for change in result["changes"])
    result.update(comparison="REGRESSION" if degraded else "UNSTABLE" if uncertain else "STABLE",
                  comparison_reason=None)
    if degraded:
        result["status"] = "FAIL"
    elif not uncertain and states == {"PASS"}:
        result["status"] = "PASS"
    return result


def run_regression(root, directory, workspace, target, repair_id, model, prepare_baseline):
    """Preserve one immutable verification receipt for the identified candidate."""
    path, code, _ = verify_candidate(root, directory, workspace, target, repair_id, model, prepare_baseline)
    return path, code


def verify_candidate(root, directory, workspace, target, repair_id, model, prepare_baseline, *,
                     parent=None, control=None, execute_side=None, local=None, windows_profile=None,
                     execution_contract=None):
    report = {"schema_version": SCHEMA_VERSION, "regression_id": directory.name, "scope": "codex-runtime",
              "target_id": target, "candidate_id": local["sha256"] if local else repair_id, "requested_judge_model": model,
              "judge_credential_env": "CODEX_API_KEY",
              "started_at": datetime.now(timezone.utc).isoformat(), "status": "STARTED", "rounds": [], "cases": [],
              "policy": {"version": POLICY_VERSION, "paired_rounds": ROUNDS,
                         "judgments_per_response": JUDGMENTS_PER_RESPONSE, "required_cases": "ALL_FROZEN_CASES"}}
    if execution_contract:
        report["execution_contract"] = {"version": execution_contract.version, "sha256": execution_contract.sha256,
                                        "parent_plan": execution_contract.parent}

    def save(filename):
        publish_run_json(directory / filename, report, os.environ.get("CODEX_API_KEY"),
                         unique_pending=execute_side is not None)

    progress = 0

    def checkpoint():
        nonlocal progress
        progress += 1
        save(f"progress-{progress:02}.json")

    save("regression-start.json")
    code = 2
    candidate = None
    try:
        require(valid_model(model), "INVALID_MODEL")
        baseline, package = prepare_baseline()
        if local:
            frozen = baseline[0].plan_ref.read()
            report["baseline"] = {"source_sha256": baseline[0].source_hash, "plan_ref": baseline[0].plan_ref.record()}
            candidate = prepare_local_candidate(root, directory, workspace, package, baseline, local, report)
            history = {"cases": []}
        else:
            artifact_id(repair_id, "repair-")
            candidate, frozen, history = prepare_candidate(root, directory, workspace, repair_id, package, baseline,
                                                           report, parent)
        comparison_base = parent or baseline
        for label, requests in (("baseline", comparison_base), ("candidate", candidate)):
            if label == "candidate" and not (local or windows_profile):
                continue
            if label == "baseline" and not windows_profile:
                continue
            if windows_profile:
                requests = [replace(request, windows_profile=windows_profile) for request in requests]
            requests, ref = bind_execution_plan(directory / f"{label}-execution-plan.json", frozen, requests)
            report[label]["execution_plan_ref"] = ref.record()
            if label == "candidate":
                candidate = requests
            else:
                comparison_base = requests
        historical = {case["test_id"]: case["attempts"][-1]["verdict"] for case in history["cases"]}
        report["dataset"] = {"path": frozen["dataset"], "sha256": frozen["dataset_sha256"]}
        report["cases"] = [{"test_id": case["test_id"], "kind": case["kind"], "required": True,
                            "historical_verdict": historical.get(case["test_id"], "NOT_OBSERVABLE"),
                            "status": "INCONCLUSIVE",
                            "input_sha256": case["input_sha256"], "expected_sha256": case["expected_sha256"],
                            "rubric_sha256": case["rubric_sha256"], "rounds": []} for case in frozen["cases"]]
        for number in range(1, ROUNDS + 1):
            pair = {"number": number, "baseline": {}, "candidate": {}}
            report["rounds"].append(pair)
            # Alternate launch order across the two rounds.
            sides = [("baseline", comparison_base), ("candidate", candidate)]
            sessions = {}
            for label, requests in sides if number % 2 else reversed(sides):
                if execute_side is None:
                    sessions[label] = run_side(root, directory, requests, model, pair[label], checkpoint, control=control)
                else:
                    sessions[label] = execute_side(number, label, requests, pair[label], checkpoint)
            for group in sessions.values():
                for session in group:
                    criteria = {key: session[key] for key in CRITERIA_FIELDS}
                    if execution_contract and execution_contract.review_guidance:
                        criteria["judge_guidance_sha256"] = session["judge_guidance_sha256"]
                    require(report.setdefault("evaluation_profile", criteria) == criteria, "EVALUATION_PROFILE_CHANGED")
            for case, base, modified in zip(report["cases"], comparison_base, candidate, strict=True):
                test_id = case["test_id"]
                case["rounds"].append({"number": number, **{
                    label: observations(directory.parent.parent, request, sessions[label], test_id)
                    for label, request in (("baseline", base), ("candidate", modified))}})
                case.update(evaluate_case(test_id, case["kind"], case["historical_verdict"], case["rounds"]))
            checkpoint()
        report["final_integrity"] = {label: RunIntegrity(requests[0], directory, directory.name, None).project()
                                     for label, requests in (("baseline", baseline), ("candidate", candidate))}
        if parent:
            report["final_integrity"]["parent"] = RunIntegrity(parent[0], directory, directory.name, None).project()
        require(all(verdict(checks.values()) == "PASS" for checks in report["final_integrity"].values()),
                "REGRESSION_INPUT_CHANGED")
        passed = all(case["status"] == "PASS" for case in report["cases"])
        incomplete = execute_side is not None and any(
            pair[side].get("resume_required") for pair in report["rounds"] for side in SIDES
        )
        report.update(status="VERIFIED" if passed else "BLOCKED_RETRY" if incomplete else "NOT_VERIFIED")
        if incomplete:
            report["error"] = "REGRESSION_SLOTS_PENDING"
        code = 0 if passed else 1
    except KeyboardInterrupt:
        report.update(status="INTERRUPTED")
        code = 130
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration) as error:
        report.update(status="ERROR", error=getattr(error, "code", "REGRESSION_INPUT_OR_EVIDENCE_ERROR"))
        if execute_side is not None and isinstance(error, LaunchBlocked):
            report.update(status="BLOCKED_RETRY", error="EXECUTION_OUTCOME_UNCONFIRMED")
    report["counts"] = dict(Counter(case["status"] for case in report["cases"]))
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    save("regression.json")
    return directory / "regression.json", code, candidate
