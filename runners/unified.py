"""Combine rule observations and independent semantic judgments for a runtime attempt."""

from collections import Counter
from dataclasses import asdict

from .contracts import ContractError
from .historical import EvidenceRef
from .integrity import UNKNOWN
from .rule_evaluation import evaluate_run


POLICY_VERSION = "1"
VERDICTS = ("PASS", "FAIL", "BLOCKED", "INCONCLUSIVE", "ERROR", "SKIPPED")
RUNTIME_ERRORS = {"INTEGRITY", "EVIDENCE_INVALID"}


def evaluate_rules(root, target, row, case, requirements, run_id, binding):
    levels = {}
    for assertion in case["assertions"]:
        requirement = requirements[assertion["requirement_id"]]
        if requirement["observation"] == "deterministic":
            levels.setdefault(assertion["expected_field"], set()).add(requirement["level"])
    advisory = {field for field, values in levels.items() if values == {"should"}}
    try:
        return evaluate_run(root, run_id, target, row, expected_attempt=binding, advisory_fields=advisory)
    except ContractError as error:
        # Preserve the index reference even when the case identity or frozen input is inconsistent.
        try:
            reference, _ = EvidenceRef.capture(root, run_id, "index", f"metadata/{run_id}/evidence-index.json",
                                               optional=True)
        except ContractError:
            reference = None
        return {"verdict": "ERROR", "evidence_index": asdict(reference) if reference else None,
                "runtime_gate_ids": ["attempt-binding"],
                "rule_results": [{"rule_id": "attempt-binding", "required": True, "status": "INCONCLUSIVE",
                                  "category": "EVIDENCE_INVALID", "reason": error.code,
                                  "evidence_refs": [asdict(reference)] if reference else []}]}


def runtime_verdict(deterministic):
    gates = [row for row in deterministic["rule_results"] if row["rule_id"] in deterministic["runtime_gate_ids"]]
    if any(row["category"] in RUNTIME_ERRORS for row in gates):
        return "ERROR"
    completion = next((row for row in gates if row["rule_id"] == "runtime-completed"), None)
    if completion and completion["status"] == "NOT_APPLICABLE":
        return "SKIPPED"
    if completion and completion["status"] == "FAIL":
        return "ERROR"
    if any(row["status"] == "BLOCKED" or row["category"] == "SKILL_INJECTION" for row in gates):
        return "BLOCKED"
    return "PASS" if gates and all(row["status"] == "PASS" for row in gates) else "INCONCLUSIVE"


def checks_for_plan(case, requirements, rows):
    observed_fields = {row["expected_field"] for row in rows}
    required_fields = {row["expected_field"] for row in rows if row["required"]}
    for assertion in case["assertions"]:
        requirement = requirements[assertion["requirement_id"]]
        observation = requirement["observation"]
        required = requirement["level"] in {"must", "forbidden"}
        field = assertion["expected_field"]
        if observation == "semantic":
            continue
        if observation == "deterministic" and field in (required_fields if required else observed_fields):
            continue
        yield {"engine": "plan", "check_id": assertion["assertion_id"], "required": required,
               "status": "INCONCLUSIVE", "reason": "NO_AUTOMATED_OBSERVATION"}


def decision(deterministic, semantic, case, requirements, *, supplemental_tool=None):
    runtime = runtime_verdict(deterministic)
    checks = []
    for row in deterministic["rule_results"]:
        engine = "runtime" if row["rule_id"] in deterministic["runtime_gate_ids"] else "deterministic"
        if supplemental_tool and row["rule_id"] == "legacy-required_tool-powershell" and engine == "deterministic":
            continue
        checks.append({"engine": engine, "check_id": row["rule_id"], "required": row["required"],
                       "status": row["status"], "reason": row["reason"], "category": row["category"]})
    if runtime != "PASS":
        reasons = [row for row in checks if row["engine"] == "runtime" and row["status"] != "PASS"]
        return {"verdict": runtime, "runtime_verdict": runtime, "checks": checks,
                "decision_code": f"RUNTIME_{runtime}", "decisive_checks": reasons,
                "failure_domains": [] if runtime == "SKIPPED" else ["runtime"], "conflicts": []}

    behavior = [row for row in deterministic["rule_results"] if row["rule_id"] not in deterministic["runtime_gate_ids"]]
    if supplemental_tool:
        checks.append({"engine": "deterministic", "check_id": supplemental_tool["check_id"], "required": True,
                       "status": supplemental_tool["status"], "reason": "DEDICATED_WINDOWS_EXECUTION",
                       "category": "RUNTIME_INTEGRATION"})
    checks.extend(checks_for_plan(case, requirements, behavior))
    if semantic is not None:
        for row in semantic["criteria"] + semantic["quality_criteria"]:
            engine = "structure" if row["reason_code"] == "SECTION_LAYOUT_VERIFIED" else "semantic"
            checks.append({"engine": engine, "check_id": row["assertion_id"], "required": row.get("level") != "should",
                           "status": row["verdict"], "reason": row["reason_code"]})
    if semantic is None or semantic["judge_status"] != "COMPLETED":
        reason = semantic.get("judge_error", "JUDGE_UNAVAILABLE") if semantic else "JUDGE_NOT_RUN"
        checks.append({"engine": "judge", "check_id": "judge-availability", "required": True,
                       "status": "BLOCKED" if semantic and semantic["judge_status"] == "BLOCKED" else "INCONCLUSIVE",
                       "reason": reason})

    required = [row for row in checks if row["required"] and row["engine"] != "runtime"]
    failed = [row for row in required if row["status"] == "FAIL"]
    blocked = [row for row in required if row["status"] == "BLOCKED"]
    invalid = [row for row in required if row.get("category") in RUNTIME_ERRORS]
    unresolved = [row for row in required if row["status"] not in ("PASS", "NOT_APPLICABLE")]
    conflicts = [row for row in checks if row["reason"] == "JUDGES_DISAGREE"]
    if (any(row["engine"] == "deterministic" and row.get("category") != "PLUGIN_REFERENCE" for row in failed)
            and semantic and semantic["semantic_verdict"] == "PASS"):
        conflicts.append({"code": "DETERMINISTIC_FAIL_SEMANTIC_PASS"})
    if failed:
        verdict, code, decisive = "FAIL", "REQUIRED_CHECK_FAILED", failed
    elif invalid:
        verdict, code, decisive = "ERROR", "REQUIRED_EVIDENCE_INVALID", invalid
    elif blocked:
        verdict, code, decisive = "BLOCKED", "REQUIRED_CHECK_BLOCKED", blocked
    elif unresolved:
        verdict, code, decisive = "INCONCLUSIVE", "REQUIRED_CHECK_UNRESOLVED", unresolved
    else:
        verdict, code, decisive = "PASS", "REQUIRED_CHECKS_PASSED", required
    failure_domains = []
    if failed:
        failure_domains.append("plugin")
    if blocked or any(row.get("category") in RUNTIME_ERRORS | {"EVIDENCE_MISSING"} for row in unresolved):
        failure_domains.append("runtime")
    if any(row["engine"] == "judge" for row in unresolved):
        failure_domains.append("judge")
    return {"verdict": verdict, "runtime_verdict": runtime, "checks": checks, "decision_code": code,
            "decisive_checks": decisive, "failure_domains": failure_domains, "conflicts": conflicts}


def summarize(session, projected):
    existing = {case["test_id"]: case for case in session["cases"]}
    cases = []
    for original in projected["cases"] if projected else ():
        case = existing.get(original["test_id"], {"test_id": original["test_id"], "attempts": []})
        for run in original["attempts"][len(case["attempts"]):]:
            case["attempts"].append({
                "run_id": run["run_id"], "attempt_id": run["run_id"], "attempt_number": len(case["attempts"]) + 1,
                "verdict": "INCONCLUSIVE", "runtime_verdict": UNKNOWN, "decision_code": "EVALUATION_NOT_COMPLETED",
                "decisive_checks": [], "failure_domains": ["evaluation"], "evidence_index": None,
            })
        final = case["attempts"][-1]
        case.update({key: final[key] for key in ("verdict", "decision_code", "decisive_checks", "failure_domains")})
        case.update(final_run_id=final["run_id"], final_attempt_id=final["attempt_id"])
        cases.append(case)
    session["cases"] = cases
    counts = Counter(case["verdict"] for case in cases)
    session["counts"] = {status: counts[status] for status in VERDICTS}
    domains = Counter(domain for case in cases for domain in case["failure_domains"])
    session["failure_domain_counts"] = dict(domains)
    session["batch_verdict"] = (
        "ERROR" if not cases or session.get("error") else next(
            (status for status in ("ERROR", "FAIL", "BLOCKED", "INCONCLUSIVE", "PASS") if counts[status]), "SKIPPED"
        )
    )


def markdown_report(session):
    lines = [f"# Unified evaluation {session['evaluation_id']}", "",
             f"- Status {session['status']}", f"- Batch verdict {session['batch_verdict']}",
             f"- [Runtime batch](../{session['batch_id']}/batch.json)", ""]
    if session.get("error"):
        lines.extend([f"Error {session['error']}", ""])
    if session.get("previous_evaluation"):
        prior = session["previous_evaluation"]["run_id"]
        lines.extend([f"[Previous evaluation](../{prior}/evaluation.json)", ""])
    lines.extend(["| Case | Attempt | Verdict | Reason |", "| --- | --- | --- | --- |"])
    for case in session["cases"]:
        for attempt in case["attempts"]:
            link = attempt["attempt_id"]
            if attempt["evidence_index"] and attempt["evidence_index"]["collection_status"] == "present":
                link = f"[{link}](../{link}/evidence-index.json)"
            lines.append(f"| {case['test_id']} | {link} | {attempt['verdict']} | {attempt['decision_code']} |")
    return "\n".join([*lines, "", "[Full decisions and evidence references](evaluation.json)", ""])
