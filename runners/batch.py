"""Run each case in its own workspace and link its evidence in a batch report."""

from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import uuid

from . import codex_runner as runner, preflight
from .qa_evidence import UNKNOWN, evaluate


STATUSES = ("PASS", "FAIL", "BLOCKED", "ERROR", "INCONCLUSIVE", "SKIPPED")
INTEGRITY_FIELDS = ("original_integrity", "execution_integrity", "evidence_completeness")
COMMON_RUNTIME_BLOCKERS = {
    "authentication_failed", "authentication_unavailable", "usage_limited", "executable_missing",
    "unsupported_cli_version", "version_probe_timeout", "isolation_unavailable", "environment_unavailable",
    "infrastructure_error", "integrity_failed", "integrity_blocked",
}


def write_json(path, value):
    return runner.save_artifact(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
                                os.environ.get("CODEX_API_KEY"))


def unrun(request, status, reason):
    run_id = uuid.uuid4().hex
    directory = request.artifact_root / "metadata" / run_id
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "run_metadata.json"
    evaluation = evaluate([], "not_run", UNKNOWN, None, request.required_tools, os.name == "nt",
                          optional_tools=request.optional_tools)
    evaluation["verdict"] = status
    for check in ("cli_execution", "environment"):
        evaluation["checks"][check] = UNKNOWN
    if status == "BLOCKED":
        evaluation["checks"]["environment"] = "BLOCKED"
    execution_status = "runner_error" if status == "ERROR" else "not_run"
    write_json(path, {
        "run_id": run_id, "target_id": request.target_id, "test_id": request.test_id,
        "batch_id": request.batch_id, "attempt": request.attempt,
        "execution_status": execution_status, "exit_code": None,
        "launch_attempted": UNKNOWN if status == "ERROR" else False,
        "qa_evaluation": evaluation, "reason": reason, "token_usage": UNKNOWN,
        "runtime_qa": "BLOCKED",
        "integrity": {**dict.fromkeys(INTEGRITY_FIELDS, "BLOCKED"),
                      "evidence_gaps": ["Runtime did not run; see reason"]},
        "artifact_paths": {"metadata": str(path)},
    })
    return runner.RunResult(run_id, execution_status, path, status)


def blockers(request, checks, common):
    if common:
        return common
    if request.required_platform and request.required_platform != sys.platform:
        return ["required_platform:" + request.required_platform]
    if request.network_required and checks["sandbox_network"]["status"] != "PASS":
        return ["sandbox_network"]
    missing = [name for name in request.required_env if not checks["environment_variables"].get(name)]
    if missing:
        return ["environment_variable:" + name for name in missing]
    return [name for name in request.required_tools if name in {"cmd", "powershell"}
            and sys.platform == "win32" and checks[name]["status"] != "PASS"]


def evidence(result):
    metadata = json.loads(result.metadata_path.read_bytes())
    integrity = {name: metadata.get("integrity", {}).get(name, "BLOCKED") for name in INTEGRITY_FIELDS}
    terminal_only = result.metadata_path.name == "integrity-end.json"
    if terminal_only:
        integrity["evidence_completeness"] = "BLOCKED"
    return {
        "run_id": result.run_id, "execution_status": result.status, "verdict": result.verdict,
        "artifact_paths": {**metadata.get("artifact_paths", {}), "metadata": str(result.metadata_path)},
        "token_usage": metadata.get("token_usage", UNKNOWN),
        "launch_attempted": metadata.get("launch_attempted", False),
        "warnings": metadata.get("qa_evaluation", {}).get("warnings", []),
        "reason": ("Run metadata could not be published; the terminal integrity record was preserved"
                   if terminal_only else metadata.get("reason")),
        "runtime_qa": metadata.get("runtime_qa", "BLOCKED"),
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
        "| Case | QA verdict | CLI status | Original | Execution integrity | Evidence completeness | Run ID | Evidence |",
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
                f"| {case['test_id']} | {attempt['runtime_qa']} | {attempt['execution_status']} | "
                f"{attempt['original_integrity']} | {attempt['execution_integrity']} | "
                f"{attempt['evidence_completeness']} | "
                f"{attempt['run_id']} | [metadata](../{path.parent.name}/{path.name})"
                f"{', ' + details if details else ''} |"
            )
    lines += ["", "## Totals", "", *(f"- {key} **{count}**" for key, count in report["counts"].items()),
              "", f"Token usage {json.dumps(report['token_usage'])}", "",
              "Cost NOT_OBSERVABLE", "", "See [batch.json](batch.json) for probe diagnostics and case details."]
    return "\n".join(lines) + "\n"


def run_batch(requests):
    started = datetime.now(timezone.utc)
    batch_id = "batch-" + uuid.uuid4().hex
    base = requests[0]
    batch_dir = base.artifact_root / "metadata" / batch_id
    batch_dir.mkdir(parents=True, exist_ok=False)
    needed_env = {name for request in requests for name in request.required_env}
    checks = preflight.inspect(base, batch_dir, needed_env)
    write_json(batch_dir / "preflight.json", checks)
    common = [name for name in preflight.COMMON_CHECKS if checks[name]["status"] != "PASS"]
    cases = []
    interrupted = False
    for request in requests:
        attempts = []
        request = replace(request, batch_id=batch_id)
        blocked = blockers(request, checks, common)
        if request.skip_reason:
            attempts.append(evidence(unrun(request, "SKIPPED", request.skip_reason)))
        elif blocked:
            attempts.append(evidence(unrun(request, "BLOCKED", blocked)))
        else:
            for attempt in range(1, request.max_attempts + 1):
                current = replace(request, attempt=attempt)
                try:
                    outcome = runner.run(current)
                    record = evidence(outcome)
                except (OSError, ValueError) as error:
                    outcome = unrun(current, "ERROR", f"Runner evidence error: {error}")
                    record = evidence(outcome)
                attempts.append(record)
                if outcome.status in COMMON_RUNTIME_BLOCKERS:
                    common = [f"runtime:{outcome.status}"]
                if outcome.status == "interrupted":
                    interrupted = True
                    common = ["batch_interrupted"]
                if (common or outcome.status not in request.retry_on or outcome.verdict != "BLOCKED"
                        or any(record[name] == "FAIL" for name in INTEGRITY_FIELDS)):
                    break
        cases.append({"test_id": request.test_id, "verdict": attempts[-1]["verdict"], "attempts": attempts})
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
        "token_usage": {"observed": dict(usage) if attempts_with_usage else UNKNOWN,
                        "attempts_with_usage": attempts_with_usage, "launched_attempts": launched_attempts,
                        "attempts_with_unknown_launch": unobserved_launches},
        "cost": UNKNOWN,
    }
    json_path = batch_dir / "batch.json"
    write_json(json_path, report)
    runner.save_artifact(batch_dir / "report.md", markdown_report(report).encode("utf-8"), os.environ.get("CODEX_API_KEY"))
    return report, json_path
