"""Evaluate frozen semantic criteria using preserved runtime evidence."""

from dataclasses import asdict, replace
from datetime import datetime, timezone
import os
from pathlib import Path
import re
from time import monotonic

from .budget import Exhausted
from .codex_runner import parse_events, publish_run_json, redact
from .contracts import (
    SCHEMA_VERSION, Axis, ContractError, PlanRef, identifier, read_relative, require_fields, strict_json, version,
)
from .drafting import contains_secret
from .historical import EvidenceRef, mapping, read_batch_record
from .integrity import UNKNOWN, json_sha256, sha256
from .judge_adapter import OPENAI_SETTINGS, JudgeError, observed_usage
from .judge_rubric import (
    CRITERIA_POLARITY_INSTRUCTIONS, CRITERIA_POLARITY_VERSION, EVIDENCE_REVIEW_INSTRUCTIONS,
    INSTRUCTIONS, JUDGMENTS, JUDGMENT_SCHEMA, PROMPT_VERSION, QUALITY_RUBRIC,
    ROW_PROPERTIES, RUBRIC_VERSION, VERIFIED_SECTIONS_INSTRUCTIONS,
)
from .qa_evidence import EXECUTABLE, evaluate, skill_injection, tool_name
from .section_evidence import section_labels
from . import unified


RUN_ID = re.compile(r"[a-f0-9]{32}")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
GATES = (Axis.CLI, Axis.TRACE_SCHEMA, Axis.INJECTION, Axis.RESPONSE, Axis.ORIGINAL, Axis.EXECUTION)
ACTION_TYPES = {"command_execution", "mcp_tool_call", "web_search", "file_change",
                "image_view", "image_generation", "collab_tool_call"}


def artifact_id(value, prefix=""):
    if not isinstance(value, str) or not value.startswith(prefix) or not RUN_ID.fullmatch(value[len(prefix):]):
        raise ContractError("INVALID_ID", "Invalid batch, run or evaluation ID")
    return value


def index_ref(index, run_id, kind, path, root):
    record = mapping(index["refs"][kind]).copy()
    record.pop("verification_status", None)
    ref = EvidenceRef(**record)
    if (ref.path, ref.kind, ref.run_id, ref.byte_range) != (path, kind, run_id, None):
        raise ContractError("BROKEN_REFERENCE", "Index reference does not belong to this attempt")
    if ref.collection_status != "present":
        raise ContractError("EVIDENCE_UNAVAILABLE", "A required evaluation artifact is incomplete")
    return ref, ref.resolve(root)


def response_evidence(root, batch_id, plan, case_id, run_id, deterministic):
    path = f"metadata/{run_id}"
    index_reference, raw_index = EvidenceRef.capture(root, run_id, "index", f"{path}/evidence-index.json")
    index = mapping(strict_json(raw_index))
    version(index["schema_version"])
    if (index["run_id"], index["batch_id"]) != (run_id, batch_id):
        raise ContractError("BROKEN_REFERENCE", "Index does not belong to the batch attempt")
    _, raw_profile = index_ref(index, run_id, "profile", f"{path}/run-profile.json", root)
    profile = mapping(strict_json(raw_profile))
    version(profile["schema_version"])
    if (profile["run_id"], profile["batch_id"], profile["test_id"], profile["plan_ref"]) != (
        run_id, batch_id, case_id, plan
    ):
        raise ContractError("BROKEN_REFERENCE", "Profile does not bind this run to the approved case")
    result = index["result"]
    if (result["execution_status"] != "exited_zero" or result["qa_verdict"] != deterministic
            or type(result["exit_code"]) is not int or result["exit_code"] != 0
            or result["termination_confirmed"] is not True or index["trace_errors"]
            or index["skill_injection"]["status"] != "PASS" or index["final_response"]["status"] != "PASS"
            or any(index["integrity"].get(axis) != "PASS" for axis in (Axis.ORIGINAL, Axis.EXECUTION))):
        raise ContractError("EVIDENCE_UNAVAILABLE", "Run index does not confirm a valid response")
    reference, raw = index_ref(index, run_id, "response", f"responses/{run_id}/response.md", root)
    events_ref, events_raw = index_ref(index, run_id, "events", f"traces/{run_id}/trace.jsonl", root)
    telemetry_ref, telemetry_raw = index_ref(index, run_id, "telemetry", f"traces/{run_id}/telemetry.json", root)
    events, errors = parse_events(events_raw)
    response = raw.decode("utf-8")
    telemetry = strict_json(telemetry_raw)
    if not isinstance(telemetry, list) or any(not isinstance(row, dict) for row in telemetry):
        raise ContractError("INVALID_EVIDENCE", "Expected telemetry rows")
    loading, _ = skill_injection(telemetry, profile["settings"]["skill_name"])
    checks = evaluate([event for _, event in events], "exited_zero", loading, response, (), False,
                      trace_errors=errors, cli_exit_code=0)["checks"]
    if any(checks[axis] != "PASS" for axis in (Axis.CLI, Axis.TRACE_SCHEMA, Axis.RESPONSE, Axis.INJECTION)):
        raise ContractError("EVIDENCE_UNAVAILABLE", "Response does not match a completed preserved trace")
    actions, action_refs = execution_evidence(events_raw, events_ref, profile["settings"]["skill_name"])
    return reference, raw, {"index": asdict(index_reference), "events": asdict(events_ref),
                            "telemetry": asdict(telemetry_ref)}, actions, action_refs


def internal_skill_read(command, tool, skill_name):
    if not skill_name:
        return False
    path = rf"\.?[/\\]?\.agents[/\\]skills[/\\]{re.escape(skill_name)}[/\\]SKILL\.md"
    args = command[EXECUTABLE.match(command).end():].strip()
    if tool in ("powershell", "pwsh"):
        prefix = re.match(r"(?i)^(?:(?:-NoProfile|-NonInteractive)\s+)*-Command\s+", args)
        if not prefix:
            return False
        args = args[prefix.end():]
        if len(args) >= 2 and args[0] == args[-1] and args[0] in "\"'":
            args = args[1:-1]
        return bool(re.fullmatch(rf"Get-Content\s+(?:-LiteralPath\s+)?([\"']?){path}\1", args, re.I))
    if tool in ("cat", "type"):
        return bool(re.fullmatch(rf"([\"']?){path}\1", args))
    return False


def execution_evidence(raw, reference, skill_name=None):
    """Project trace-backed action lifecycles without forwarding raw tool output."""
    actions = {}
    offset = 0
    for line in raw.splitlines(keepends=True):
        start, offset = offset, offset + len(line)
        if not line.strip():
            continue
        event = strict_json(line)
        item = event.get("item")
        if event["type"] not in ("item.started", "item.updated", "item.completed") or not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind not in ACTION_TYPES:
            continue
        identity = item.get("id")
        key = (kind, identity if isinstance(identity, str) and identity else start)
        summary = {**actions.get(key, ({}, None))[0], "type": kind, "phase": event["type"]}
        if kind == "command_execution":
            command = item.get("command")
            name = tool_name(command)
            if re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", name):
                summary["tool"] = name
            if isinstance(command, str):
                summary["command"] = command[:1000]
                summary["command_truncated"] = len(command) > 1000
                if EXECUTABLE.match(command) and internal_skill_read(command, name, skill_name):
                    summary["purpose"] = "internal_skill_read"
            if type(item.get("exit_code")) is int and event["type"] == "item.completed":
                summary["exit_code"] = item["exit_code"]
        status = item.get("status")
        if status in ("in_progress", "completed", "failed"):
            summary["status"] = status
        if kind == "command_execution":
            if event["type"] != "item.completed":
                summary["outcome"] = "attempted"
            elif status == "failed" or summary.get("exit_code", 0) != 0:
                summary["outcome"] = "failed"
            elif status == "completed" and summary.get("exit_code") == 0:
                summary["outcome"] = "succeeded"
            else:
                summary["outcome"] = "unknown"
        actions[key] = (summary, replace(reference, byte_range=(start, offset)))
    summaries, refs = [], {}
    for number, (summary, ref) in enumerate(actions.values(), start=1):
        summaries.append({"id": number, **summary})
        refs[number] = ref
    return summaries, refs


def case_data(root, rows, case, requirements, *, guidance_requirements=()):
    line = case["dataset_line"]
    if type(line) is not int or not 1 <= line <= len(rows):
        raise ContractError("BROKEN_REFERENCE", "Frozen dataset line does not exist")
    row = strict_json(rows[line - 1])
    bindings = case["assertions"]
    if (row["test_id"] != case["test_id"] or sha256(row["input"].encode("utf-8")) != case["input_sha256"]
            or json_sha256(row["expected"]) != case["expected_sha256"]
            or json_sha256(bindings) != case["rubric_sha256"]):
        raise ContractError("PLAN_CHANGED", "Frozen case hash mismatch")
    criteria = {}
    guidance = {}
    unavailable = {}
    guidance_ids = dict.fromkeys((*case["requirement_ids"], *guidance_requirements))
    for requirement_id in guidance_ids:
        requirement = requirements[requirement_id]
        source = requirement["source"]
        try:
            data = read_relative(root, source["path"])
            first, last = source["first_line"], source["last_line"]
            lines = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").split("\n")
            count = len(lines) - (lines[-1] == "")
            if sha256(data) != source["sha256"] or not 1 <= first <= last <= count:
                raise ContractError("SOURCE_CHANGED", "Frozen criterion source differs")
            guidance[requirement_id] = {
                **{key: requirement[key] for key in ("statement", "level", "conditions") if key in requirement},
                "source_excerpt": "\n".join(lines[first - 1:last]),
            }
        except (ContractError, UnicodeError):
            continue
    for binding in bindings:
        requirement_id = binding["requirement_id"]
        requirement = requirements[requirement_id]
        if requirement["observation"] != "semantic":
            continue
        key = identifier(binding["assertion_id"])
        criteria[key] = {**binding, "expected": row["expected"][binding["expected_field"]],
                         "requirement": requirement}
        if "rubric" not in binding:
            unavailable[key] = "RUBRIC_UNAVAILABLE"
        elif requirement_id not in guidance:
            unavailable[key] = "SOURCE_UNVERIFIABLE"
    if len(guidance) != len(guidance_ids):
        unavailable["quality.plugin_instructions"] = "SOURCE_UNVERIFIABLE"
    return row["input"], criteria, guidance, unavailable


def criterion_record(criterion, verdict, reason, **fields):
    record = {"assertion_id": criterion["assertion_id"], "verdict": verdict, "reason_code": reason,
              "citations": [], "execution_citations": [], **fields}
    if "requirement" in criterion:
        requirement = criterion["requirement"]
        record.update(requirement_id=criterion["requirement_id"], level=requirement["level"],
                      source=requirement["source"])
    return record


def validate_judgments(payload, criteria, reference, raw, action_refs):
    require_fields(payload, ("judgments",))
    if not isinstance(payload["judgments"], list):
        raise JudgeError("JUDGE_INVALID_OUTPUT")
    found = {}
    for row in payload["judgments"]:
        require_fields(row, ROW_PROPERTIES)
        key, rationale, quotes, ids = (row[field] for field in
                                        ("assertion_id", "rationale", "quotes", "execution_evidence_ids"))
        if (not isinstance(key, str) or key not in criteria or key in found or row["verdict"] not in JUDGMENTS
                or not isinstance(rationale, str) or not rationale.strip()
                or not isinstance(quotes, list) or any(not isinstance(quote, str) or not quote.strip() for quote in quotes)
                or len(quotes) != len(set(quotes))
                or not isinstance(ids, list) or any(type(item) is not int for item in ids)
                or len(ids) != len(set(ids))):
            raise JudgeError("JUDGE_INVALID_OUTPUT")
        found[key] = row
    if found.keys() != criteria.keys():
        raise JudgeError("JUDGE_INVALID_OUTPUT")

    for key, criterion in criteria.items():
        row = found[key]
        citations = []
        for quote in row["quotes"]:
            data = quote.encode("utf-8")
            start = raw.find(data)
            if start >= 0 and raw.find(data, start + 1) < 0:
                citations.append(asdict(replace(reference, byte_range=(start, start + len(data)))))
        action_citations = [asdict(action_refs[item]) for item in row["execution_evidence_ids"] if item in action_refs]
        verdict = row["verdict"]
        if (len(citations) != len(row["quotes"]) or len(action_citations) != len(row["execution_evidence_ids"])
                or verdict != "INCONCLUSIVE" and not (citations or action_citations)):
            yield criterion_record(criterion, "INCONCLUSIVE", "CITATION_UNVERIFIABLE", rationale=row["rationale"])
        else:
            reason = "JUDGE_UNCERTAIN" if verdict == "INCONCLUSIVE" else "CITATIONS_VERIFIED"
            yield criterion_record(criterion, verdict, reason, rationale=row["rationale"],
                                   citations=citations, execution_citations=action_citations)


def secret_present(value):
    return contains_secret(value, os.environ.get("CODEX_API_KEY"))


def assess_attempt(root, session, case, run, data, adapter, previous, *, verified_index=None,
                   review_evidence=False, section_checks=None, improved_prompt_assertion=None,
                   explicit_polarity=False, review_guidance="", section_fallback=False):
    if (review_evidence or section_checks or explicit_polarity or review_guidance) and previous is not None:
        raise ValueError("Evidence review requires independent votes")
    instructions = INSTRUCTIONS
    if section_checks:
        instructions = VERIFIED_SECTIONS_INSTRUCTIONS
    elif review_evidence or review_guidance:
        instructions = EVIDENCE_REVIEW_INSTRUCTIONS
    fields = ("assertion_id", "requirement_id", "expected", "rubric")
    if explicit_polarity:
        instructions += CRITERIA_POLARITY_INSTRUCTIONS
        fields += ("expected_field",)
    if review_guidance:
        instructions += "\n\n" + review_guidance
    run_id = artifact_id(run["run_id"])
    case_input, case_criteria, guidance, unavailable_criteria = data
    quality = {key: {"assertion_id": key} for key in QUALITY_RUBRIC}
    criteria = {**case_criteria, **quality}
    original_axes = {axis: state for axis, state in run["axes"].items() if axis != Axis.SEMANTIC}
    record = {"run_id": run_id, "execution_status": run["execution_status"],
              "deterministic_verdict": run["verdict"], "deterministic_axes": original_axes,
              "runtime_usage": run.get("token_usage", UNKNOWN), "judge_usage": UNKNOWN,
              "observed_model": UNKNOWN, "rubric_sha256": case["rubric_sha256"],
              "judge_status": "NOT_APPLICABLE", "criteria": [], "quality_criteria": []}
    if review_evidence or section_checks or explicit_polarity or review_guidance:
        record["judge_prompt_sha256"] = sha256(instructions.encode("utf-8"))
    if explicit_polarity:
        record["criteria_polarity_version"] = CRITERIA_POLARITY_VERSION

    def unavailable(verdict, reason):
        return {field: [criterion_record(item, verdict, reason) for item in group.values()]
                for field, group in (("criteria", case_criteria), ("quality_criteria", quality))}

    if verified_index is None and any(original_axes[axis] != "PASS" for axis in GATES):
        record.update(judge_status=UNKNOWN, semantic_verdict=UNKNOWN,
                      **unavailable(UNKNOWN, "RUNTIME_EVIDENCE_UNAVAILABLE"))
        return record
    try:
        ref, raw, evidence, actions, action_refs = response_evidence(
            root, session["batch_id"], session["plan_ref"], case["test_id"], run_id,
            run.get("step6_verdict", run["verdict"]),
        )
        if verified_index is not None and evidence["index"]["sha256"] != verified_index["sha256"]:
            raise ContractError("EVIDENCE_CHANGED", "Evidence index changed after rule evaluation")
        evidence["response"] = asdict(ref)
        evidence_sha256 = json_sha256(evidence)
        if previous and previous["evidence_sha256"] != evidence_sha256:
            raise ContractError("EVIDENCE_CHANGED", "Retry input differs from the previous evaluation")
        record.update(evidence=evidence, evidence_sha256=evidence_sha256)
    except (OSError, ValueError, KeyError, TypeError) as error:
        record.update(judge_status=UNKNOWN, semantic_verdict="INCONCLUSIVE",
                      **unavailable("INCONCLUSIVE", getattr(error, "code", "INVALID_EVIDENCE")))
        if previous:
            record["retry_anchor"] = previous
        return record

    judgments = [criterion_record(criteria[key], "INCONCLUSIVE", reason)
                 for key, reason in unavailable_criteria.items()]
    judge_criteria = {key: item for key, item in criteria.items() if key not in unavailable_criteria}
    verified_checks = []
    for key, expected in (section_checks or {}).items():
        criterion = judge_criteria.get(key)
        if criterion is None or criterion.get("expected_field") != "required_response_structure":
            raise ValueError("Section evidence must bind to an available response structure criterion")
        seen = section_labels(raw, expected)
        labels = [title for title, _ in seen]
        verdict = "PASS" if labels == list(expected) else "FAIL"
        if section_fallback and verdict != "PASS":
            continue
        del judge_criteria[key]
        citations = [asdict(replace(ref, byte_range=bounds)) for _, bounds in seen]
        judgments.append(criterion_record(criterion, verdict, "SECTION_LAYOUT_VERIFIED", citations=citations))
        verified_checks.append({"assertion_id": key, "observed_labels": labels, "expected_labels": expected,
                                "byte_ranges": [bounds for _, bounds in seen], "verdict": verdict})
    payload = {
        "quality_criteria": {key: rule for key, rule in QUALITY_RUBRIC.items() if key in judge_criteria},
        "criteria": [{field: item[field] for field in fields}
                     for key, item in case_criteria.items() if key in judge_criteria],
        "untrusted_data": {"case_input": case_input, "plugin_guidance": guidance,
                           "plugin_response": raw.decode("utf-8"), "observed_actions": actions},
    }
    if verified_checks:
        payload["verified_case_checks"] = verified_checks
    input_hash = json_sha256(payload)
    if previous and previous.get("judge_input_sha256") not in (None, input_hash):
        record.update(judge_status=UNKNOWN, semantic_verdict="INCONCLUSIVE", retry_anchor=previous,
                      **unavailable("INCONCLUSIVE", "JUDGE_INPUT_CHANGED"))
        return record
    started = monotonic()
    try:
        if secret_present(payload):
            raise JudgeError("JUDGE_INPUT_REDACTION_REQUIRED")
        record["judge_input_sha256"] = input_hash
        adapter_data = {**payload, "run_id": run_id} if session["adapter"] == "fixture" else payload
        output = adapter(instructions, adapter_data)
        record["judge_usage"] = observed_usage(output.usage)
        if not valid_model(output.model):
            raise JudgeError("JUDGE_INVALID_MODEL")
        record["observed_model"] = output.model
        if secret_present(output.payload):
            raise JudgeError("JUDGE_OUTPUT_REDACTION_REQUIRED")
        for row in validate_judgments(output.payload, judge_criteria, ref, raw, action_refs):
            if row["assertion_id"] == improved_prompt_assertion and row["verdict"] == "PASS":
                bounds = verified_checks[0]["byte_ranges"]
                if (verified_checks[0]["verdict"] != "PASS" or not any(
                        bounds[1][1] <= cite["byte_range"][0] < cite["byte_range"][1] <= bounds[2][0]
                        for cite in row.get("citations", ()))):
                    row.update(verdict="INCONCLUSIVE", reason_code="CITATION_OUTSIDE_IMPROVED_PROMPT")
            judgments.append(row)
        record["judge_status"] = "COMPLETED"
    except KeyboardInterrupt:
        record.update(judge_status="INTERRUPTED", judge_error="JUDGE_INTERRUPTED")
    except Exhausted as error:
        record.update(judge_status="BLOCKED", judge_error="JUDGE_BUDGET_BLOCKED", budget_stage=error.stage)
    except Exception as error:
        code = "JUDGE_ADAPTER_ERROR"
        if isinstance(error, JudgeError):
            code = str(error) if re.fullmatch(r"JUDGE_[A-Z_]+", str(error)) and not secret_present(str(error)) else code
            if valid_model(error.model):
                record["observed_model"] = error.model
            usage = observed_usage(error.usage)
            if usage != UNKNOWN:
                record["judge_usage"] = usage
            if type(error.http_status) is int and 100 <= error.http_status <= 599:
                record["judge_http_status"] = error.http_status
        elif isinstance(error, TimeoutError):
            code = "JUDGE_TIMEOUT"
        elif isinstance(error, (ValueError, TypeError, KeyError, AttributeError)):
            code = "JUDGE_INVALID_OUTPUT"
        record.update(judge_status="ERROR", judge_error=code)
    finally:
        record["judge_duration_ms"] = round((monotonic() - started) * 1000)
    if record["judge_status"] in ("ERROR", "INTERRUPTED", "BLOCKED"):
        judgments.extend(criterion_record(item, "INCONCLUSIVE", record["judge_error"])
                         for item in judge_criteria.values())
    if previous:
        record["recovered"] = (
            previous["judge_status"] in ("ERROR", "INTERRUPTED") and record["judge_status"] == "COMPLETED"
        )
    for item in judgments:
        history = previous["votes"].get(item["assertion_id"], []) if previous else []
        votes = list(history)
        if item["verdict"] in ("PASS", "FAIL") and item["reason_code"] != "SECTION_LAYOUT_VERIFIED":
            votes.append({"evaluation_id": session["evaluation_id"], "verdict": item["verdict"],
                          "adapter": session["adapter"]})
        item["votes"] = votes
        if (item["verdict"] in ("PASS", "FAIL")
                and len({vote["verdict"] for vote in votes if vote["adapter"] == session["adapter"]}) > 1):
            item.update(verdict="INCONCLUSIVE", reason_code="JUDGES_DISAGREE")
        field = "quality_criteria" if item["assertion_id"] in quality else "criteria"
        record[field].append(item)
    verdicts = [item["verdict"] for item in record["quality_criteria"]]
    case_verdicts = [item["verdict"] for item in record["criteria"] if item["level"] in ("must", "forbidden")]
    verdicts.extend(case_verdicts or [item["verdict"] for item in record["criteria"]])
    record["semantic_verdict"] = next(state for state in ("FAIL", "INCONCLUSIVE", "PASS") if state in verdicts)
    return record


def valid_model(model):
    return isinstance(model, str) and model != UNKNOWN and MODEL_ID.fullmatch(model) and not secret_present(model)


def load_previous(root, previous_id, session):
    if not previous_id:
        return {}
    artifact_id(previous_id, "evaluation-")
    ref, raw = EvidenceRef.capture(root, previous_id, "evaluation", f"metadata/{previous_id}/evaluation.json")
    prior = mapping(strict_json(raw))
    version(prior["schema_version"])
    if (prior["evaluation_id"] != previous_id
            or any(prior.get(key) != session[key] for key in
                   ("batch", "plan_ref", "rubric_version", "quality_rubric_sha256", "prompt_version", "prompt_sha256",
                    "output_schema_sha256"))):
        raise ContractError("EVALUATION_MISMATCH", "Previous evaluation has a different batch, plan or rubric")
    session["previous_evaluation"] = asdict(ref)
    anchors = {}
    for case in prior["cases"]:
        for run in case["attempts"]:
            run = run.get("semantic", run)
            if not run:
                continue
            if "retry_anchor" in run:
                anchors[run["run_id"]] = run["retry_anchor"]
            elif "evidence_sha256" in run:
                anchors[run["run_id"]] = {
                    "evidence_sha256": run["evidence_sha256"],
                    "judge_input_sha256": run.get("judge_input_sha256"),
                    "judge_status": run["judge_status"],
                    "votes": {item["assertion_id"]: item["votes"]
                              for item in run["criteria"] + run["quality_criteria"] if "votes" in item},
                }
    return anchors


def markdown_report(session):
    batch_id = session["batch_id"]
    lines = [
        f"# Semantic evaluation {session['evaluation_id']}", "",
        f"- Status {session['status']}",
        f"- [Runtime batch](../{batch_id}/batch.json)",
        f"- Plan {session.get('plan_ref', {}).get('plan_id', UNKNOWN)}",
        f"- Rubric version {session['rubric_version']} and evaluator prompt version {session['prompt_version']}",
        f"- Judge adapter {session['adapter']} and requested model {session['requested_model']}",
    ]
    if session.get("previous_evaluation"):
        previous_id = session["previous_evaluation"]["run_id"]
        lines.append(f"- [Previous evaluation](../{previous_id}/evaluation.json)")
    if session.get("error"):
        lines.append(f"- Error {session['error']}")
    lines += ["", "| Case | Run | Runtime verdict | Semantic verdict | Judge status | Runtime categories |",
              "| --- | --- | --- | --- | --- | --- |"]
    for case in session["cases"]:
        for run in case["attempts"]:
            run_id = run["run_id"]
            link = f"[{run_id}](../{run_id}/evidence-index.json)" if "evidence" in run else run_id
            judge = run.get("judge_error", run["judge_status"])
            lines.append(f"| {case['test_id']} | {link} | {run['deterministic_verdict']} |"
                         f" {run['semantic_verdict']} | {judge} |"
                         f" {', '.join(run['error_categories'])} |")
    lines += ["", "| Run | Criterion | Verdict | Reason | Verified citations |",
              "| --- | --- | --- | --- | --- |"]
    for case in session["cases"]:
        for run in case["attempts"]:
            for item in run["quality_criteria"] + run["criteria"]:
                lines.append(f"| {run['run_id']} | {item['assertion_id']} | {item['verdict']} |"
                             f" {item['reason_code']} | {len(item['citations']) + len(item['execution_citations'])} |")
    lines += [
        "", "[Evaluation JSON](evaluation.json) contains criterion verdicts, citations, unobserved axes, "
        "infrastructure categories, and observed token usage for runtime and evaluation. "
        "Cost is NOT_OBSERVABLE.", "",
    ]
    return "\n".join(lines)


def run_evaluation(root: Path, directory: Path, target, path, approved_id, batch_id, model, adapter_name,
                   adapter, previous_id=None, *, combine=False, journal=None, imports=None, vote=None,
                   stop_on_service_limit=False, partial_batch=None, isolate_requests=False,
                   execution_contract=None, side=None, selected_cases=None, polarity_cases=(), baseline_judge=None):
    artifact_id(batch_id, "batch-")
    identifier(target)
    if not re.fullmatch(r"plan-[a-f0-9]{64}", approved_id):
        raise ContractError("INVALID_ID", "Invalid approved plan ID")
    if previous_id:
        artifact_id(previous_id, "evaluation-")
    if not valid_model(model):
        raise ContractError("INVALID_MODEL", "Invalid requested model ID")
    root_artifacts = directory.parent.parent
    session = {"schema_version": SCHEMA_VERSION, "evaluation_id": directory.name,
               "started_at": datetime.now(timezone.utc).isoformat(), "target_id": target, "batch_id": batch_id,
               "approved_plan_id": approved_id, "rubric_version": RUBRIC_VERSION,
               "prompt_version": PROMPT_VERSION, "prompt_sha256": sha256(INSTRUCTIONS.encode("utf-8")),
               "output_schema_sha256": json_sha256(JUDGMENT_SCHEMA), "quality_rubric": QUALITY_RUBRIC,
               "quality_rubric_sha256": json_sha256(QUALITY_RUBRIC),
               "judge_settings": OPENAI_SETTINGS if adapter_name == "openai" else {},
               "adapter": adapter_name, "requested_model": model, "previous_evaluation_id": previous_id}
    if combine:
        session.update(engine="unified", decision_policy_version=unified.POLICY_VERSION)
    if execution_contract:
        session["execution_contract_sha256"] = execution_contract.sha256
    review_guidance = execution_contract.review_guidance if execution_contract else ""
    if review_guidance:
        session["judge_guidance_sha256"] = sha256(review_guidance.encode("utf-8"))
    publish_run_json(directory / "evaluation-start.json", session, os.environ.get("CODEX_API_KEY"),
                     unique_pending=journal is not None)
    session.update(status="COMPLETED", cases=[], cost=UNKNOWN)
    projected = None
    try:
        if partial_batch is None:
            batch_ref, raw_batch = EvidenceRef.capture(root_artifacts, batch_id, "batch",
                                                       f"metadata/{batch_id}/batch.json")
        else:
            batch_ref = EvidenceRef(**partial_batch)
            raw_batch = batch_ref.resolve(root_artifacts)
        batch = mapping(strict_json(raw_batch))
        candidate = read_batch_record(batch)
        plan = mapping(candidate["plan_ref"])
        require_fields(plan, ("schema_version", "plan_id", "sha256"))
        if (plan["plan_id"] != approved_id or candidate["batch_id"] != batch_id or candidate["target_id"] != target):
            raise ContractError("PLAN_CHANGED", "Batch does not belong to the approved plan and target")
        body = PlanRef(plan["schema_version"], approved_id, path.absolute(), plan["sha256"]).read()
        if body["target_id"] != target:
            raise ContractError("PLAN_CHANGED", "Plan belongs to a different target")
        projected = candidate
        session.update(batch=asdict(batch_ref), plan_ref=plan, runtime_usage=projected["token_usage"],
                       runtime_exit_code=projected["exit_code"])
        previous = load_previous(root_artifacts, previous_id, session)
        dataset = read_relative(root, body["dataset"])
        if sha256(dataset) != body["dataset_sha256"]:
            raise ContractError("DATASET_CHANGED", "Frozen dataset bytes changed")
        rows = dataset.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        requirements = {entry["requirement_id"]: entry for entry in body["spec"]["requirements"]}
        frozen = {entry["test_id"]: entry for entry in body["cases"]}
        projected_ids = {entry["test_id"] for entry in projected["cases"]}
        if not (projected_ids <= frozen.keys() if partial_batch else projected_ids == frozen.keys()):
            raise ContractError("PLAN_CHANGED", "Batch and plan cases differ")
        for case, raw_case in zip(projected["cases"], batch["cases"], strict=True):
            case_id = case["test_id"]
            if selected_cases is not None and case_id not in selected_cases:
                continue
            if partial_batch and case_id in batch["pending_cases"]:
                continue
            frozen_case = frozen[case_id]
            observation = execution_contract.observations.get(case_id, {}) if execution_contract else {}
            data = case_data(root, rows, frozen_case, requirements, guidance_requirements=(
                execution_contract.guidance_requirements if execution_contract else ()))
            preserved, request, imported = (imports or {}).get(case_id, (None, None, None))
            case_artifacts = preserved.root if preserved else root_artifacts
            source_batch_id = preserved.batch_id if preserved else batch_id
            source_session = {**session, "batch_id": source_batch_id} if preserved else session
            result = {"test_id": case_id, "deterministic_verdict": case["verdict"],
                      "first_failure_run_id": raw_case.get("first_failure_run_id"),
                      "runtime_recovered": raw_case.get("recovered", UNKNOWN), "attempts": []}
            session["cases"].append(result)
            for number, (run, raw) in enumerate(zip(case["attempts"], raw_case["attempts"], strict=True), 1):
                run_id = artifact_id(run["run_id"])
                prior_run_id = case["attempts"][number - 2]["run_id"] if number > 1 else None
                deterministic = None
                if combine:
                    binding = {"batch_id": source_batch_id, "attempt": number, "plan_ref": plan,
                               "first_run_id": case["attempts"][0]["run_id"], "previous_run_id": prior_run_id}
                    row = strict_json(rows[frozen_case["dataset_line"] - 1])
                    deterministic = unified.evaluate_rules(case_artifacts, target, row, frozen_case, requirements,
                                                           run_id, binding)
                assessed = None
                if deterministic is None or unified.runtime_verdict(deterministic) == "PASS":
                    selected_adapter = adapter
                    provenance = {}
                    if journal and adapter_name == "openai":
                        def selected_adapter(instructions, payload):
                            if execution_contract:
                                reusable = execution_contract.vote(side, frozen_case, run_id, vote, model,
                                                                   instructions, payload)
                                if reusable:
                                    output, provenance["judge_import"] = reusable
                                    return output
                            if preserved and baseline_judge:
                                reusable = baseline_judge(run_id, instructions, payload)
                                if reusable:
                                    output, provenance["judge_import"] = reusable
                                    return output
                            if preserved and not observation and not review_guidance:
                                try:
                                    output = preserved.judge(request, imported, vote, json_sha256(payload))
                                except (OSError, ValueError, KeyError, TypeError) as error:
                                    provenance["judge_import_rejected"] = getattr(error, "code", str(error))
                                else:
                                    provenance["judge_import"] = preserved.links[vote - 1]["report"]
                                    return output
                            if execution_contract:
                                return adapter(run_id, instructions, payload, case_id)
                            return adapter(run_id, instructions, payload)

                    assessed = assess_attempt(case_artifacts, source_session, frozen_case,
                                              {**run, "step6_verdict": raw.get("step6_verdict", run["verdict"]),
                                               "token_usage": raw.get("token_usage", UNKNOWN)},
                                              data, selected_adapter,
                                              None if observation or case_id in polarity_cases else previous.get(run_id),
                                              verified_index=deterministic["evidence_index"] if deterministic else None,
                                              section_checks=observation.get("sections"),
                                              improved_prompt_assertion=observation.get("improved_prompt_assertion"),
                                              explicit_polarity=case_id in polarity_cases,
                                              review_guidance=review_guidance,
                                              section_fallback=observation.get("section_fallback", False))
                    assessed.update(provenance, error_categories=raw.get("error_categories", []),
                                    launch_attempted=run["launch_attempted"],
                                    previous_run_id=raw.get("previous_run_id"))
                if combine:
                    supplemental = execution_contract.windows if observation.get("powershell") else None
                    outcome = unified.decision(deterministic, assessed, frozen_case, requirements,
                                               supplemental_tool=supplemental)
                    result["attempts"].append({
                        **outcome, "run_id": run_id, "attempt_id": run_id, "attempt_number": number,
                        "previous_run_id": prior_run_id, "execution_status": run["execution_status"],
                        "evidence_index": deterministic["evidence_index"],
                        "deterministic": deterministic, "semantic": assessed,
                        **({"runtime_import": {key: imported[key] for key in ("archive", "batch", "round", "side")}}
                           if imported else {}),
                    })
                else:
                    result["attempts"].append(assessed)
                if assessed is None:
                    continue
                if assessed["judge_status"] == "INTERRUPTED":
                    raise KeyboardInterrupt
                if stop_on_service_limit and assessed.get("judge_http_status") == 429:
                    raise Exhausted("judge_service_rate_limit")
                pause_reason = assessed.get("budget_stage")
                if stop_on_service_limit and pause_reason in ("request_outcome_unconfirmed", "launch_gate_unavailable"):
                    if isolate_requests and pause_reason == "request_outcome_unconfirmed":
                        session.setdefault("quarantined", []).append(run_id)
                    else:
                        session.update(status="BLOCKED_RETRY", error=pause_reason)
                if stop_on_service_limit and pause_reason and pause_reason not in (
                    "request_outcome_unconfirmed", "launch_gate_unavailable",
                ):
                    raise Exhausted(pause_reason)
                if assessed["judge_status"] == "ERROR":
                    if session["status"] != "BLOCKED_RETRY":
                        session["status"] = "ERROR"
    except KeyboardInterrupt:
        session["status"] = "INTERRUPTED"
    except Exhausted as error:
        session.update(status="BLOCKED_RETRY", error=error.stage)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        session.update(status="ERROR", error=getattr(error, "code", "INVALID_EVALUATION_INPUT"))
    if combine:
        unified.summarize(session, projected)
    if journal:
        session["budget"] = journal.budget.summary()
    session["finished_at"] = datetime.now(timezone.utc).isoformat()
    path = directory / "evaluation.json"
    publish_run_json(path, session, os.environ.get("CODEX_API_KEY"),
                     unique_pending=journal is not None)
    report = unified.markdown_report(session) if combine else markdown_report(session)
    if journal:
        report += f"\n## Shared budget\n\n`{session['budget']}`\n"
    with (directory / "report.md").open("x", encoding="utf-8", newline="\n") as file:
        file.write(redact(report.encode("utf-8"), os.environ.get("CODEX_API_KEY")).decode("utf-8"))
    code = {"COMPLETED": 0, "ERROR": 2, "INTERRUPTED": 130, "BLOCKED_RETRY": 1}[session["status"]]
    if combine and code == 0:
        verdict = session["batch_verdict"]
        code = 0 if verdict in ("PASS", "SKIPPED") else 2 if verdict == "ERROR" else 1
    return path, code
