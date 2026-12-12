"""Orchestrate evidence-backed candidate repair and local approval."""

from datetime import datetime, timezone
import os
import time
import uuid

from .budget import Exhausted, Spending, remaining
from .candidate_repair import repair_candidate
from .codex_runner import publish_run_json
from .contracts import ContractError, SCHEMA_VERSION
from .failure_analysis import analyze_evaluation
from .integrity import RunIntegrity, json_sha256, verdict
from .judge_adapter import JudgeError, JudgeOutput, OPENAI_SETTINGS
from .regression import capture, run_side, verify_candidate
from .schedule import judge_child
from .semantic import valid_model


MAX_REPAIRS = 3
INTEGRITY_ERRORS = {
    "BASELINE_MISMATCH", "SNAPSHOT_INVALID", "SOURCE_CHANGED", "PARENT_CHANGED", "PLAN_CHANGED", "DATASET_CHANGED",
    "EXPECTATIONS_CHANGED", "REGRESSION_INPUT_CHANGED", "CANDIDATE_MANIFEST_MISMATCH",
    "CANDIDATE_DIFF_MISMATCH", "CANDIDATE_CHANGE_MISMATCH", "CANDIDATE_COPY_MISMATCH",
    "EXECUTED_SOURCE_MISMATCH", "INTEGRITY_FAILED", "EVIDENCE_CHANGED", "BATCH_EVIDENCE_CHANGED",
    "ANALYSIS_MISMATCH",
}


class LoopControl:
    def __init__(self, directory, limits, spending, max_seconds, *, started=None):
        self.directory = directory
        self.limits = limits
        self.deadline = (time.monotonic() if started is None else started) + max_seconds
        self.spending = Spending(spending, self)
        self.calls = []
        self.runtime_retries = 0
        self.exhausted_stage = None

    def charged_calls(self):
        return (row for row in self.calls if row.get("request_state") not in ("not_started", "rejected"))

    def time_summary(self):
        return {"remaining_work_seconds": max(0, self.deadline - time.monotonic())}

    def admit(self, kind):
        try:
            self.spending.admit(kind)
        except Exhausted as error:
            self.exhausted_stage = error.stage
            raise

    def check_limits(self):
        if self.exhausted_stage:
            raise Exhausted(self.exhausted_stage)
        budget = self.spending.summary()
        self.exhausted_stage = next((name for name in ("tokens", "cost_microusd") if budget[name]["exceeded"]),
                                    None)
        if budget["time"]["remaining_work_seconds"] <= 0:
            self.exhausted_stage = "batch_time"
        if self.exhausted_stage:
            raise Exhausted(self.exhausted_stage)

    def record_runtime(self, request, record):
        if record["launch_attempted"] is False:
            return
        self.runtime_retries += request.attempt > 1 and record["launch_attempted"] is True
        self.calls.append({"kind": "runtime", "run_id": record["run_id"], "attempt": request.attempt,
                           "request_state": "processed" if record["turn_completed"] else "unknown",
                           "usage": record["token_usage"], "cost_microusd": record["cost_microusd"]})

    def model_call(self, kind, model, instructions, payload):
        self.admit(kind)
        timeout = remaining(self.deadline, OPENAI_SETTINGS["timeout_seconds"], kind + "_time")
        number = len(self.calls) + 1
        row = {"kind": kind, "requested_model": model, "input_sha256": json_sha256(payload)}
        save(self.directory / f"call-{number:04}-start.json", row)
        try:
            value = judge_child(model, instructions, payload, timeout)
            if error := value.get("error"):
                raise JudgeError(error, **{key: item for key, item in value.items() if key != "error"})
            output = JudgeOutput(**value["output"])
            row.update(request_state="processed", model=output.model, usage=output.usage)
            return output
        except JudgeError as error:
            row.update(request_state=error.request_state, model=error.model, usage=error.usage,
                       error=str(error), http_status=error.http_status)
            if time.monotonic() >= self.deadline:
                self.exhausted_stage = kind + "_time"
            raise
        finally:
            self.calls.append(row)
            save(self.directory / f"call-{number:04}-end.json", row)

    def check_batch(self, batch):
        attempts = [attempt for case in batch["cases"] for attempt in case["attempts"]]
        if any(attempt["original_integrity"] == "FAIL" for attempt in attempts):
            raise ContractError("INTEGRITY_FAILED", "Runtime detected changed original inputs")
        self.check_limits()
        if batch["budget"]["blocked"]:
            self.exhausted_stage = batch["budget"]["blocked"][0]["stage"]
            raise Exhausted(self.exhausted_stage)
        if any(case["attempts"][-1]["execution_status"] != "exited_zero" for case in batch["cases"]):
            raise ContractError("RUNTIME_ENVIRONMENT_ERROR", "A required Runtime case could not complete")
        if any(rule["required"] and rule["category"] == "POWERSHELL_INIT"
               for case in batch["cases"] for rule in case["attempts"][-1].get("rule_evaluation", {}).get("rule_results", [])):
            raise ContractError("RUNTIME_ENVIRONMENT_ERROR", "A required Runtime tool encountered a host error")

    def check_evaluation(self, session):
        self.check_limits()
        if session.get("error"):
            raise ContractError(session["error"], "The unified evaluation could not be trusted")
        final = [case["attempts"][-1] for case in session["cases"]]
        if any(attempt["runtime_verdict"] != "PASS" for attempt in final):
            raise ContractError("RUNTIME_ENVIRONMENT_ERROR", "Runtime evidence did not pass verification")
        if session["status"] != "COMPLETED" or any(
            (attempt.get("semantic") or {}).get("judge_status") != "COMPLETED" for attempt in final
        ):
            raise ContractError("EVALUATION_UNAVAILABLE", "Required model evaluation could not complete")


def save(path, value):
    publish_run_json(path, value, os.environ.get("CODEX_API_KEY"))


def stage_directory(loop_dir, prefix):
    path = loop_dir.parent / (prefix + "-" + uuid.uuid4().hex)
    path.mkdir()
    return path


def evidence(directory, kind, filename):
    return capture(directory.parent.parent, directory.name, kind, filename)


def failure_signature(evaluation):
    return json_sha256(sorted(
        (case["test_id"], check["engine"], check["check_id"])
        for case in evaluation["cases"] for check in case["attempts"][-1]["checks"]
        if check["required"] and check["status"] == "FAIL"
    ))


def comparison_stop(regression, next_signature, failure_signatures):
    cases = regression["cases"]
    if any(case["comparison"] == "REGRESSION" or case["newly_blocked"] for case in cases):
        return "NEW_REGRESSION"
    if regression["status"] == "VERIFIED":
        return "ALL_REQUIRED_CHECKS_PASSED"
    if any(case["comparison"] != "STABLE" for case in cases):
        return "QUALITY_IMPROVEMENT_UNCONFIRMED"
    if next_signature in failure_signatures:
        return "REPEATED_FAILURE"
    if not any(change["change"] == "IMPROVED" for case in cases for change in case["changes"]):
        return "NO_QUALITY_IMPROVEMENT"
    return None


def run_auto_repair(root, directory, workspace, target, target_config, prepare_baseline,
                    repair_model, judge_model, spending, max_seconds):
    started = time.monotonic()
    control = None
    report = {"schema_version": SCHEMA_VERSION, "loop_id": directory.name, "scope": "codex-runtime",
              "target_id": target, "status": "STARTED", "started_at": datetime.now(timezone.utc).isoformat(),
              "max_repairs": MAX_REPAIRS, "repair_attempts": 0, "runtime_retries": 0,
              "max_seconds": max_seconds, "spending_limits": vars(spending), "iterations": [],
              "requested_repair_model": repair_model, "requested_judge_model": judge_model,
              "approval": None}
    save(directory / "auto-repair-start.json", report)
    checkpoint_number = 0
    original = None
    active = None

    def checkpoint():
        nonlocal checkpoint_number
        checkpoint_number += 1
        report["runtime_retries"] = control.runtime_retries
        report["budget"] = control.spending.summary()
        save(directory / f"progress-{checkpoint_number:03}.json", report)

    def finish_iteration(reason):
        active["status"] = "CONTINUED" if reason is None else status
        active["stop_reason"] = reason
        active["runtime_retries"] = control.runtime_retries - active["runtime_retries_before"]
        save(directory / f"iteration-{active['number']:02}.json", active)

    def check_original():
        original[0].plan_ref.read()
        checks = RunIntegrity(original[0], directory, directory.name, None).project()
        report["original_integrity"] = checks
        if verdict(checks.values()) != "PASS":
            raise ContractError("INTEGRITY_FAILED", "Original inputs no longer match the frozen plan")

    reason = "INPUT_OR_EVIDENCE_ERROR"
    status = "HELD"
    try:
        if not valid_model(repair_model) or not valid_model(judge_model) or max_seconds <= 0:
            raise ContractError("INVALID_LOOP_OPTIONS", "Use valid model IDs and a positive time limit")
        original, _ = prepare_baseline()
        original_ref = original[0].plan_ref
        control = LoopControl(directory, original[0].limits, spending, max_seconds, started=started)
        control.admit("runtime")
        check_original()
        report["baseline"] = baseline = {"plugin_version": original[0].plugin_version,
                                         "source_sha256": original[0].source_hash, "plan_ref": original_ref.record()}
        evaluation, = run_side(root, directory, original, judge_model, baseline, checkpoint,
                               control=control, repetitions=1)
        check_original()
        parent = None
        seen_hashes = {original[0].source_hash}
        baseline["failure_signature"] = failure_signature(evaluation)
        failures = {baseline["failure_signature"]}
        if evaluation["batch_verdict"] == "PASS":
            reason = "BASELINE_ALREADY_PASSES"
            status = "BASELINE_PASSED"
        else:
            reason = "MAX_REPAIR_ATTEMPTS_REACHED"
            for number in range(1, MAX_REPAIRS + 1):
                active = {"number": number, "parent_version": (parent or original)[0].plugin_version,
                          "parent_sha256": (parent or original)[0].source_hash,
                          "runtime_retries_before": control.runtime_retries,
                          "input_evaluation_id": evaluation["evaluation_id"]}
                report["iterations"].append(active)
                check_original()
                control.check_limits()
                diagnosis = stage_directory(directory, "analysis")
                active["analysis_id"] = diagnosis.name
                checkpoint()
                ref = (parent or original)[0].plan_ref
                _, code = analyze_evaluation(root, diagnosis, target, evaluation["evaluation_id"],
                                             ref.path, ref.plan_id)
                active["analysis"], analysis = evidence(diagnosis, "failure-analysis", "failure-analysis.json")
                if code or not analysis["auto_repair_targets"]:
                    reason = "INSUFFICIENT_REPAIR_EVIDENCE"
                    break
                control.admit("repair")
                repair = stage_directory(directory, "repair")
                report["repair_attempts"] += 1
                active["repair_id"] = repair.name
                checkpoint()
                _, code = repair_candidate(root, repair, workspace, target, target_config, diagnosis.name,
                                           original_ref.path, original_ref.plan_id, repair_model,
                                           parent_request=parent[0] if parent else None,
                                           adapter=lambda model, data: control.model_call("repair", model, None, data))
                active["repair"], receipt = evidence(repair, "repair", "repair.json")
                active.update(candidate_version=receipt.get("candidate_version"),
                              candidate_sha256=receipt.get("after_sha256"), changes=receipt.get("changes", []),
                              diff=receipt.get("diff"), candidate_path=receipt.get("candidate_path"))
                if code == 130:
                    raise KeyboardInterrupt
                check_original()
                control.check_limits()
                if code:
                    error = receipt.get("error") or "REPAIR_FAILED"
                    if error in INTEGRITY_ERRORS or error == "BUDGET_EXHAUSTED":
                        raise ContractError(error, "Candidate repair stopped")
                    active["error"] = error
                    reason = ("INSUFFICIENT_REPAIR_EVIDENCE" if error in
                              {"NO_ELIGIBLE_REPAIRS", "REPAIR_NEEDS_REVIEW", "REPAIR_CONTEXT_UNAVAILABLE",
                               "UNSUPPORTED_REPAIR", "INVALID_REPAIR_CONTENT"} else "REPAIR_UNAVAILABLE")
                    break
                if receipt["after_sha256"] in seen_hashes:
                    reason = "REPEATED_CANDIDATE_HASH"
                    break
                seen_hashes.add(receipt["after_sha256"])
                regression = stage_directory(directory, "regression")
                active["regression_id"] = regression.name
                checkpoint()
                _, code, candidate = verify_candidate(
                    root, regression, workspace, target, repair.name, judge_model, prepare_baseline,
                    parent=parent, control=control,
                )
                active["regression"], result = evidence(regression, "regression", "regression.json")
                active.update(regression_status=result["status"], verdict_counts=result["counts"],
                              execution_rounds=result["rounds"])
                if code == 130:
                    raise KeyboardInterrupt
                check_original()
                if code == 2:
                    raise ContractError(result["error"], "Candidate verification stopped")
                latest = result["rounds"][-1]["candidate"]["evaluations"][-1]["evaluation_id"]
                active["evaluation"], evaluation = capture(directory.parent.parent, latest, "evaluation",
                                                           "evaluation.json")
                signature = failure_signature(evaluation)
                active["failure_signature"] = signature
                decision = comparison_stop(result, signature, failures)
                if decision == "ALL_REQUIRED_CHECKS_PASSED":
                    control.check_limits()
                    report["approval"] = {"state": "PENDING_APPROVAL", "candidate_id": repair.name,
                                          **result["candidate"], "verification": active["regression"]}
                    status = "PENDING_APPROVAL"
                if decision:
                    reason = decision
                    break
                failures.add(signature)
                parent = candidate
                if number < MAX_REPAIRS:
                    finish_iteration(None)
                    active = None
                    checkpoint()
    except KeyboardInterrupt:
        reason, status = "INTERRUPTED", "INTERRUPTED"
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        code = getattr(error, "code", "INPUT_OR_EVIDENCE_ERROR")
        report["error"] = code
        reason = "ORIGINAL_OR_CANDIDATE_INTEGRITY_VIOLATION" if code in INTEGRITY_ERRORS else code
    if control is not None:
        if active is not None:
            finish_iteration(reason)
        report.update(runtime_retries=control.runtime_retries, budget=control.spending.summary(),
                      budget_stop_stage=control.exhausted_stage)
    report.update(status=status, stop_reason=reason, finished_at=datetime.now(timezone.utc).isoformat())
    path = directory / "auto-repair.json"
    save(path, report)
    code = 0 if status in {"PENDING_APPROVAL", "BASELINE_PASSED"} else 130 if status == "INTERRUPTED" else 1
    return path, code
