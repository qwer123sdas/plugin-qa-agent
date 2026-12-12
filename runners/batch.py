"""Run each case in its own workspace and link its evidence in a batch report."""

from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
import uuid

from . import attempt_evidence, codex_runner as runner, preflight
from .budget import Exhausted, remaining
from .contracts import ContractError, identifier, verify_request
from .integrity import read_regular
from .qa_evidence import HOST_CATEGORIES, UNKNOWN, evaluate
from .recovery import LaunchBlocked, launch_gate
from .rule_evaluation import evaluate_run


STATUSES = ("PASS", "FAIL", "BLOCKED", "ERROR", "INCONCLUSIVE", "SKIPPED")
INTEGRITY_FIELDS = ("original_integrity", "execution_integrity", "evidence_completeness")
COMMON_RUNTIME_BLOCKERS = {
    "authentication_failed", "authentication_unavailable", "usage_limited", "rate_limited", "executable_missing",
    "unsupported_cli_version", "version_probe_timeout", "isolation_unavailable", "environment_unavailable",
    "infrastructure_error", "integrity_failed", "integrity_blocked",
    "launch_blocked",
}


def write_json(path, value):
    return runner.publish_run_json(path, value, os.environ.get("CODEX_API_KEY"))


def unrun(request, status, reason, *, category=None, budget_stage=None):
    run_id = request.reserved_run_id or uuid.uuid4().hex
    directory = request.artifact_root / "metadata" / run_id
    directory.mkdir(parents=True, exist_ok=False)
    if request.preflight_path is not None:
        runner.save_artifact(directory / "preflight.json", read_regular(request.preflight_path),
                             os.environ.get("CODEX_API_KEY"))
    path = directory / "run_metadata.json"
    evaluation = evaluate([], "not_run", UNKNOWN, None, request.required_tools, os.name == "nt",
                          optional_tools=request.optional_tools)
    evaluation["verdict"] = status
    for check in ("cli_execution", "environment"):
        evaluation["checks"][check] = UNKNOWN
    if status == "BLOCKED":
        evaluation["checks"]["environment"] = "BLOCKED"
    if category:
        evaluation["error_categories"].append(category)
    execution_status = ("budget_exhausted" if budget_stage else "runner_error" if status == "ERROR" else "not_run")
    profile = runner.publish_run_json(
        directory / "run-profile.json",
        attempt_evidence.profile(request, run_id, os.environ.get("PLUGIN_QA_CAPTURE_TELEMETRY") == "1"),
        os.environ.get("CODEX_API_KEY"),
    )
    integrity = dict.fromkeys(INTEGRITY_FIELDS, "BLOCKED")
    index = attempt_evidence.index(request, run_id, checks=evaluation["checks"], integrity=integrity,
                                   result={"execution_status": execution_status, "exit_code": None,
                                           "termination_confirmed": None, "qa_verdict": status,
                                           "plugin_function": UNKNOWN, "error_categories": evaluation["error_categories"]})
    index_path = runner.publish_run_json(directory / "evidence-index.json", index, os.environ.get("CODEX_API_KEY"))
    write_json(path, {
        "run_id": run_id, "target_id": request.target_id, "test_id": request.test_id,
        "batch_id": request.batch_id, "attempt": request.attempt,
        "execution_status": execution_status, "exit_code": None,
        "launch_attempted": UNKNOWN if status == "ERROR" else False,
        "qa_evaluation": evaluation, "reason": reason, "token_usage": UNKNOWN,
        "budget": {"exhausted_stage": budget_stage}, "cost": UNKNOWN,
        "runtime_qa": "BLOCKED",
        "integrity": {**integrity,
                      "evidence_gaps": ["Runtime did not run; see reason"]},
        "artifact_paths": {"metadata": str(path), "profile": profile, "evidence_index": index_path},
        "first_run_id": index["first_run_id"], "previous_run_id": request.previous_run_id,
        "evidence_collection": index["collection_status"], "termination_confirmed": None,
        **({"schema_version": request.plan_ref.schema_version, "plan_ref": request.plan_ref.record(),
            "plan_check": {"status": UNKNOWN}} if request.plan_ref else {}),
    })
    return runner.RunResult(run_id, execution_status, path, status)


def blockers(request, checks, common):
    if common:
        return common
    if checks.get("skill_discovery", {}).get("status") == "BLOCKED":
        return ["skill_discovery"]
    if request.required_platform and request.required_platform != sys.platform:
        return ["required_platform:" + request.required_platform]
    if request.network_required and checks["sandbox_network"]["status"] != "PASS":
        return ["sandbox_network"]
    missing = [name for name in request.required_env if not checks["environment_variables"].get(name)]
    if missing:
        return ["environment_variable:" + name for name in missing]
    return [name for name in request.required_tools if name in {"cmd", "powershell"}
            and sys.platform == "win32" and checks[name]["status"] != "PASS"]


def blocker_category(blocked, checks):
    if len(blocked) == 1 and blocked[0].startswith("runtime:"):
        return HOST_CATEGORIES.get(blocked[0].removeprefix("runtime:"), "RUNTIME_ENV")
    if blocked == ["authentication"] and checks["authentication"]["status"] == "BLOCKED":
        return "AUTH"
    if "skill_discovery" in blocked:
        return "SKILL_DISCOVERY"
    if "powershell" in blocked:
        return "POWERSHELL_INIT"
    return "RUNTIME_ENV"


def evidence(result):
    try:
        metadata = json.loads(result.metadata_path.read_bytes())
    except (OSError, ValueError):
        metadata = {}
    directory = result.metadata_path.parent
    integrity = {name: metadata.get("integrity", {}).get(name, "BLOCKED") for name in INTEGRITY_FIELDS}
    terminal_only = result.metadata_path.name != "run_metadata.json" or not metadata
    if terminal_only:
        integrity["evidence_completeness"] = "BLOCKED"
    paths = {**metadata.get("artifact_paths", {}), "metadata": str(result.metadata_path)}
    for kind, name in (("profile", "run-profile.json"), ("evidence_index", "evidence-index.json"),
                       ("evidence_start", "evidence-start.json")):
        if (path := directory / name).is_file():
            paths[kind] = str(path)
    return {
        "run_id": result.run_id, "execution_status": result.status,
        "verdict": "ERROR" if terminal_only else result.verdict,
        "artifact_paths": paths,
        "exit_code": metadata.get("exit_code"),
        "termination_confirmed": metadata.get("termination_confirmed"),
        "evidence_collection": metadata.get("evidence_collection", UNKNOWN),
        "token_usage": metadata.get("token_usage", UNKNOWN),
        "launch_attempted": metadata.get("launch_attempted", UNKNOWN),
        "process_started": metadata.get("process_started", UNKNOWN),
        "process_status": metadata.get("process_status"),
        "turn_completed": metadata.get("turn_completed", False),
        "cost_microusd": metadata.get("cost_microusd", UNKNOWN),
        "warnings": metadata.get("qa_evaluation", {}).get("warnings", []),
        "checks": metadata.get("qa_evaluation", {}).get("checks", {}),
        "error_categories": metadata.get("qa_evaluation", {}).get("error_categories", ["EVIDENCE_STORAGE"]
                                                                                if terminal_only else []),
        "plugin_function": metadata.get("qa_evaluation", {}).get("plugin_function", UNKNOWN),
        "budget": metadata.get("budget", {}),
        "reason": ("Run metadata could not be published; the terminal integrity record was preserved"
                   if result.metadata_path.name == "integrity-end.json" else
                   "Run metadata unavailable" if terminal_only else
                   metadata.get("reason", metadata.get("error") or metadata.get("qa_evaluation", {}).get("reason"))),
        "runtime_qa": metadata.get("runtime_qa", "BLOCKED"),
        **({"plan_check": metadata["plan_check"]} if "plan_check" in metadata else {}),
        **integrity,
    }


def markdown_report(report):
    lines = [
        f"# Runtime QA batch {report['batch_id']}", "",
        f"Target {report['target_id']} · Batch exit {report['exit_code']}", "",
        "## Preflight", "", "| Check | Status |", "|---|---|",
    ]
    for name, check in report["preflight"].items():
        if "status" in check:
            lines.append(f"| {name} | {check['status']} |")
    lines += [
        "", "## Cases", "",
        "| Case | QA verdict | CLI status | Categories | Plugin function | Recovered | Run ID | Evidence |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for case in report["cases"]:
        for attempt in case["attempts"]:
            path = Path(attempt["artifact_paths"]["metadata"])
            details = ", ".join(
                f"[{kind}](../../{Path(value).parent.parent.name}/{Path(value).parent.name}/{Path(value).name})"
                for kind, value in attempt["artifact_paths"].items() if kind != "metadata"
            )
            lines.append(
                f"| {case['test_id']} | {attempt['verdict']} | {attempt['execution_status']} | "
                f"{', '.join(attempt['error_categories'])} | {attempt['plugin_function']} | {case['recovered']} | "
                f"{attempt['run_id']} | [metadata](../{path.parent.name}/{path.name})"
                f"{', ' + details if details else ''} |"
            )
    lines += ["", "## Totals", "", *(f"- {key} **{count}**" for key, count in report["counts"].items()),
              "", f"Token usage {json.dumps(report['token_usage'])}", "",
              f"Plugin function failures **{report['plugin_function_failures']}**", "",
              f"Budget {json.dumps(report['budget'])}", "", "Cost NOT_OBSERVABLE", "",
              "See [batch.json](batch.json) for probe diagnostics and case details."]
    return "\n".join(lines) + "\n"


def run_batch(requests, *, journal=None, batch_id=None, control=None, recovered_preflight=None,
              isolate_requests=False, external_quarantine=None, allowed_cases=None):
    started = datetime.now(timezone.utc)
    start_clock = time.monotonic()
    batch_id = identifier(journal.batch_id if journal else batch_id or "batch-" + uuid.uuid4().hex)
    base = requests[0]
    for request in requests:
        if request.plan_ref != base.plan_ref:
            raise ContractError("PLAN_CHANGED", "Batch requests must share one approved plan")
        if request.limits != base.limits:
            raise ValueError("Batch requests must share one budget")
        verify_request(request)
    limits = base.limits
    work_deadline = (journal.deadline if journal else
                     start_clock + limits.batch_seconds - limits.cleanup_seconds)
    if control is not None:
        work_deadline = min(work_deadline, control.deadline)
    batch_dir = base.artifact_root / "metadata" / batch_id
    batch_dir.mkdir(parents=True, exist_ok=journal is not None)
    report_dir = journal.revision if journal else batch_dir
    needed_env = {name for request in requests for name in request.required_env}
    recovery_blockers = []
    budget_blocks = []
    quarantined = journal.verify_recovery(isolate_requests=True) if journal and isolate_requests else {}
    quarantined.update(external_quarantine or {})
    pending_launch = any(request.test_id not in quarantined and journal.load_case(request.test_id) is None
                         and (allowed_cases is None or request.test_id in allowed_cases) for request in requests
                         ) if journal and isolate_requests else True
    try:
        if recovered_preflight is not None:
            if not journal or any(journal.load_case(request.test_id) is None for request in requests):
                raise ValueError("Recovered preflight requires a fully checkpointed batch")
            checks = recovered_preflight
        elif not pending_launch:
            checks = {name: preflight.result(UNKNOWN, "No eligible Runtime launch") for name in preflight.COMMON_CHECKS}
        else:
            remaining(work_deadline, limits.preflight_seconds, "batch_time")
            with launch_gate(batch_dir.parent):
                if journal:
                    journal.begin_preflight()
                checks = preflight.inspect(replace(base, work_deadline=work_deadline), report_dir, needed_env)
                if journal:
                    journal.end_preflight()
    except Exhausted as error:
        checks = {name: preflight.result(UNKNOWN, "Preflight did not run") for name in preflight.COMMON_CHECKS}
        checks["budget"] = preflight.result("BLOCKED", str(error))
    except LaunchBlocked as error:
        if journal:
            raise
        checks = {name: preflight.result(UNKNOWN, "Preflight did not run") for name in preflight.COMMON_CHECKS}
        checks["process_quiescence"] = preflight.result("BLOCKED", str(error))
        recovery_blockers = ["process_quiescence"]
    write_json(report_dir / "preflight.json", checks)
    common = recovery_blockers or [name for name in preflight.COMMON_CHECKS if checks[name]["status"] != "PASS"]
    cases = []
    interrupted = False
    paused = False
    launches = journal.runtime_launches() if journal else 0
    for case_number, request in enumerate(requests, start=1):
        if request.test_id in quarantined:
            continue
        if journal and (saved := journal.load_case(request.test_id)):
            cases.append(saved)
            continue
        if allowed_cases is not None and request.test_id not in allowed_cases:
            continue
        attempts = journal.runtime_attempts(request.test_id) if journal else []
        request = replace(request, batch_id=batch_id,
                          skill_discovery=checks.get("skill_discovery", {}).get("status", UNKNOWN),
                          work_deadline=work_deadline,
                          preflight_path=report_dir / "preflight.json" if journal or base.windows_profile == "mxc" else None)
        blocked = blockers(request, checks, common)
        prior_finished = attempts and (len(attempts) >= request.max_attempts or not retryable(request, attempts[-1]))
        next_request = replace(request, attempt=len(attempts) + 1,
                               first_run_id=attempts[0]["run_id"] if attempts else None,
                               previous_run_id=attempts[-1]["run_id"] if attempts else None)
        if prior_finished:
            pass
        elif request.skip_reason:
            attempts.append(evidence(unrun(request, "SKIPPED", request.skip_reason)))
        elif blocked and "budget" not in checks:
            attempts.append(evidence(unrun(next_request, "BLOCKED", blocked,
                                           category=blocker_category(blocked, checks))))
        else:
            for attempt in range(len(attempts) + 1, request.max_attempts + 1):
                current = replace(request, attempt=attempt,
                                  first_run_id=attempts[0]["run_id"] if attempts else None,
                                  previous_run_id=attempts[-1]["run_id"] if attempts else None)
                try:
                    if "budget" in checks:
                        raise Exhausted("batch_time" if time.monotonic() >= work_deadline else "preflight")
                    if case_number > limits.max_cases:
                        raise Exhausted("case_count")
                    if launches >= limits.max_launches:
                        raise Exhausted("launch_count")
                    remaining(work_deadline, limits.model_seconds, "batch_time")
                    if control is not None:
                        control.admit("runtime")
                    if journal:
                        journal.budget.admit("runtime")
                        current = replace(current, reserved_run_id=uuid.uuid4().hex)
                        journal.begin_runtime(current)
                    outcome = runner.run(current)
                    record = evidence(outcome)
                    if journal:
                        journal.end_runtime(current, record)
                except Exhausted as error:
                    outcome = unrun(current, "BLOCKED", str(error), category="BUDGET_EXHAUSTED",
                                    budget_stage=error.stage)
                    record = evidence(outcome)
                except (OSError, ValueError) as error:
                    if journal and current.reserved_run_id:
                        raise
                    outcome = unrun(current, "ERROR", f"Runner evidence error: {error}")
                    record = evidence(outcome)
                record.update(first_run_id=current.first_run_id or outcome.run_id, previous_run_id=current.previous_run_id)
                attempts.append(record)
                if control is not None:
                    control.record_runtime(current, record)
                if record["launch_attempted"] is not False:
                    launches += 1
                if outcome.status == "budget_exhausted":
                    budget_blocks.append({"test_id": request.test_id, "run_id": outcome.run_id,
                                          "stage": record["budget"].get("exhausted_stage")})
                if outcome.status in COMMON_RUNTIME_BLOCKERS:
                    common = [f"runtime:{outcome.status}"]
                if record["termination_confirmed"] is False:
                    common = ["process_quiescence"]
                if outcome.status == "interrupted":
                    interrupted = True
                    common = ["batch_interrupted"]
                if journal and journal.unresolved_runtime(record):
                    break
                if common or not retryable(request, record):
                    break
        paused = journal and (interrupted or journal.unresolved_runtime(attempts[-1])
                              or attempts[-1]["execution_status"] == "launch_blocked")
        if request.rule_case is not None:
            for record in attempts:
                rules = evaluate_run(request.artifact_root, record["run_id"], request.target_id, request.rule_case)
                record.update(step6_verdict=record["verdict"], rule_evaluation=rules, verdict=rules["verdict"],
                              plugin_function=rules["plugin_function"],
                              error_categories=list(dict.fromkeys(
                                  [category for category in record["error_categories"]
                                   if not category.startswith("PLUGIN_")] + rules["error_categories"]
                              )))
        first_failure = next((record for record in attempts if record["verdict"] not in {"PASS", "SKIPPED"}), None)
        case = {"test_id": request.test_id, "verdict": attempts[-1]["verdict"], "attempts": attempts,
                "first_failure_run_id": first_failure["run_id"] if first_failure else None,
                "recovered": first_failure is not None and attempts[-1]["verdict"] == "PASS"}
        cases.append(case)
        if journal:
            if (isolate_requests and not request.skip_reason
                    and attempts[-1]["launch_attempted"] is False and (blocked or "budget" in checks)):
                continue
            if paused:
                if isolate_requests and journal.unresolved_runtime(attempts[-1]):
                    quarantined[request.test_id] = attempts[-1]["run_id"]
                if (not isolate_requests or interrupted or attempts[-1]["termination_confirmed"] is not True
                        or attempts[-1]["execution_status"] in {"rate_limited", "usage_limited", "launch_blocked"}):
                    break
                continue
            journal.save_case(case)
            if isolate_requests and attempts[-1]["execution_status"] in {"rate_limited", "usage_limited"}:
                break
    verdicts = Counter(case["verdict"] for case in cases)
    counts = {status: verdicts[status] for status in STATUSES}
    usage = Counter()
    attempts_with_usage = 0
    launched_attempts = 0
    unobserved_launches = 0
    for case in cases:
        for attempt in case["attempts"]:
            launched_attempts += attempt["launch_attempted"] is True
            unobserved_launches += attempt["launch_attempted"] == UNKNOWN
            if isinstance(attempt["token_usage"], dict) and attempt["token_usage"]:
                usage.update(attempt["token_usage"])
                attempts_with_usage += 1
    if interrupted:
        exit_code = 130
    elif len(cases) != len(requests) or (journal and paused):
        exit_code = 1
    elif counts["ERROR"]:
        exit_code = 2
    elif (counts["PASS"] and counts["PASS"] + counts["SKIPPED"] == len(requests)
          and all(attempt[name] == "PASS"
                  for case in cases if case["verdict"] != "SKIPPED"
                  for attempt in case["attempts"] for name in INTEGRITY_FIELDS)):
        exit_code = 0
    else:
        exit_code = 1
    report = {
        "batch_id": batch_id, "target_id": base.target_id, "started_at": started.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(), "exit_code": exit_code,
        "preflight": checks, "counts": counts, "cases": cases,
        "plugin_function_failures": sum(case["attempts"][-1]["plugin_function"] == "FAIL" for case in cases),
        "budget": {"limits": asdict(limits), "elapsed_seconds": time.monotonic() - start_clock,
                   "launch_slots_used": launches, "blocked": budget_blocks},
        "token_usage": {"observed": dict(usage) if attempts_with_usage else UNKNOWN,
                        "attempts_with_usage": attempts_with_usage, "launched_attempts": launched_attempts,
                        "attempts_with_unknown_launch": unobserved_launches},
        "cost": UNKNOWN,
    }
    if base.plan_ref:
        report["schema_version"] = base.plan_ref.schema_version
        report["plan_ref"] = base.plan_ref.record()
    if journal:
        report["budget"]["shared"] = journal.budget.summary()
    if isolate_requests:
        report["quarantined"] = quarantined
        report["pending_cases"] = [request.test_id for request in requests if not journal.load_case(request.test_id)]
    json_path = report_dir / "batch.json"
    write_json(json_path, report)
    runner.save_artifact(report_dir / "report.md", markdown_report(report).encode("utf-8"), os.environ.get("CODEX_API_KEY"))
    return report, json_path


def retryable(request, record):
    return (record["execution_status"] in request.retry_on and record["verdict"] == "BLOCKED"
            and (record["launch_attempted"] is False or record["termination_confirmed"] is True)
            and all(record[name] != "FAIL" for name in INTEGRITY_FIELDS))
