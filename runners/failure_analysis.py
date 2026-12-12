"""Read-only diagnosis of unified Codex Runtime QA evaluations."""

from dataclasses import asdict, replace
import os
from pathlib import PurePosixPath
import re

from . import unified
from .codex_runner import publish_run_json
from .contracts import SCHEMA_VERSION, ContractError, PlanRef, identifier, read_relative, strict_json, version
from .historical import EvidenceRef, mapping, read_batch_record
from .integrity import json_sha256, sha256
from .semantic import artifact_id, response_evidence


INSTRUCTIONS = "PLUGIN_INSTRUCTIONS"
BEHAVIOR = "OUTPUT_OR_FUNCTION"
STRUCTURE = "REFERENCE_OR_SKILL_STRUCTURE"
RUNTIME = "RUNTIME_OR_EXTERNAL_TOOL"
CRITERIA = "TEST_OR_EVALUATION_CRITERIA"
UNKNOWN = "INSUFFICIENT_EVIDENCE"

LINK = re.compile(r"(?<!!)\[[^\[\]]+\]\((?:\./)?((?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.md)\)")
RUNTIME_CATEGORIES = {"AUTH", "POWERSHELL_INIT", "RUNTIME_ENV", "QUOTA", "RATE_LIMIT", "NETWORK",
                      "TIMEOUT", "BUDGET_EXHAUSTED", "INTEGRITY_UNAVAILABLE"}


def finding(category, code, basis, *, certainty="CONFIRMED", check=None, requirements=(), refs=(),
            related_files=(), defect=None):
    return {
        "category": category, "code": code, "certainty": certainty, "basis": basis,
        "check_id": check, "requirements": list(requirements), "evidence_refs": list(refs),
        "related_files": sorted(set(related_files) | {item["source"]["path"] for item in requirements}),
        "defect_location": defect, "plugin_fixability": "CONFIRMED" if defect else
        "UNDETERMINED" if certainty != "CONFIRMED" or category == BEHAVIOR else "EXCLUDED",
        "auto_repair_eligible": False,
    }


def requirement_links(case, requirements, engine, key, field=None):
    return [
        {"assertion_id": assertion["assertion_id"], "expected_field": assertion["expected_field"],
         **{name: requirement[name] for name in ("requirement_id", "level", "source")}}
        for assertion in case["assertions"]
        for requirement in (requirements[assertion["requirement_id"]],)
        if (engine == "deterministic" and field is not None and field == assertion["expected_field"]
            and requirement["observation"] == engine
            or engine in ("plan", "semantic") and key == assertion["assertion_id"])
    ]


def contradictory_rules(rules):
    opposites = {"response_contains": "response_excludes", "required_tool": "forbidden_tool"}
    for rule in rules:
        opposite = opposites.get(rule.get("kind"))
        if opposite and rule["required"]:
            for other in rules:
                if other.get("kind") == opposite and other["required"] and other["expected"] == rule["expected"]:
                    yield rule, other


def broken_reference(root, artifacts, refs, link, rule):
    """Correlate a frozen Markdown link with verified evidence of an absent staged file."""
    source = link["source"]
    raw = read_relative(root, source["path"])
    if sha256(raw) != source["sha256"]:
        return
    lines = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    stage = strict_json(EvidenceRef(**refs["integrity_pre-launch"]).resolve(artifacts))
    files = stage["workspace"]["files"]
    # The frozen source path and the staged instruction must agree by path suffix and bytes.
    staged = [path for path, digest in files.items()
              if path.startswith(".agents/skills/") and len(PurePosixPath(path).parts) >= 4
              and digest == [len(raw), source["sha256"]]
              and source["path"].endswith("/" + "/".join(PurePosixPath(path).parts[2:]))]
    if len(staged) != 1:
        return
    direct = rule["kind"] == "required_reference"
    if not direct:
        observed = EvidenceRef(**refs["events"])
        trace = observed.resolve(artifacts).splitlines(keepends=True)
    for number in range(source["first_line"], source["last_line"] + 1):
        line = lines[number - 1]
        if line.startswith(("    ", "\t")) or "`" in line:
            continue
        for match in LINK.finditer(line):
            relative = match[1]
            expected = (PurePosixPath(staged[0]).parent / relative).as_posix()
            missing = (PurePosixPath(source["path"]).parent / relative).as_posix()
            if expected.casefold() in {name.casefold() for name in files}:
                continue
            try:
                read_relative(root, missing)
            except ContractError as error:
                if not isinstance(error.__cause__, FileNotFoundError):
                    continue
            else:
                continue
            defect = {"path": source["path"], "line": number, "missing_path": missing, "sha256": source["sha256"]}
            if direct:
                if relative == rule["expected"] and rule["actual"] == {"path": expected, "present": False}:
                    yield defect, None
                continue
            for command in rule["actual"]:
                if command["status"] != "FAIL" or command["exit_code"] != 1 or command["host_error"]:
                    continue
                i = command["trace_line"] - 1
                event = strict_json(trace[i])
                item = event["item"]
                invocation = item.get("command")
                program, _, diagnostic = item.get("aggregated_output", "").strip().partition(": ")
                if (event["type"] == "item.completed" and item.get("type") == "command_execution"
                        and invocation in (f"cat {expected}", f"cat ./{expected}")
                        and PurePosixPath(program).name in ("cat", "cat.exe")
                        and diagnostic == f"{invocation.removeprefix('cat ')}: No such file or directory"):
                    start = sum(map(len, trace[:i]))
                    yield defect, asdict(replace(observed, byte_range=(start, start + len(trace[i]))))


def semantic_refs(root, binding, run, semantic, item):
    response, raw, evidence, _, actions = response_evidence(
        root, binding["batch_id"], binding["plan_ref"], run["test_id"], run["run_id"], run["step6_verdict"]
    )
    evidence["response"] = asdict(response)
    if semantic["evidence_sha256"] != json_sha256(evidence):
        raise ContractError("EVIDENCE_CHANGED", "Semantic evidence has changed")
    refs = []
    for citation in item["citations"]:
        ref = EvidenceRef(**citation)
        if replace(ref, byte_range=None) != response or ref.byte_range is None:
            raise ContractError("INVALID_EVIDENCE", "Response citation does not belong to this attempt")
        quote = ref.resolve(root)
        start = raw.find(quote)
        if start != ref.byte_range[0] or raw.find(quote, start + 1) >= 0:
            raise ContractError("INVALID_EVIDENCE", "Response citation is ambiguous")
        refs.append(asdict(ref))
    for citation in item["execution_citations"]:
        ref = EvidenceRef(**citation)
        if isinstance(ref.byte_range, list):
            ref = replace(ref, byte_range=tuple(ref.byte_range))
        if ref not in actions.values():
            raise ContractError("INVALID_EVIDENCE", "Execution citation does not match an observed action")
        refs.append(asdict(ref))
    if not refs:
        raise ContractError("INVALID_EVIDENCE", "Conclusive semantic failure requires citations")
    return refs


def classify(check, rule, semantic_item, context):
    engine, status, category, reason = (check[key] for key in ("engine", "status", "category", "reason"))
    key = check["check_id"]
    if category in ("INTEGRITY", "EVIDENCE_INVALID", "INTEGRITY_UNAVAILABLE"):
        return finding(UNKNOWN, "INTEGRITY_OR_EVIDENCE_INVALID",
                       "A runtime integrity or evidence prerequisite failed validation.", **context)
    if category in RUNTIME_CATEGORIES:
        return finding(RUNTIME, category, rule["reason"], **context)
    if category in ("SKILL_DISCOVERY", "SKILL_INJECTION"):
        return finding(STRUCTURE, category, "Discovery or injection failed. The recorded probe cannot establish "
                       "whether Skill layout, staging or the host caused it.", certainty="SUSPECTED", **context)
    if reason == "SOURCE_UNVERIFIABLE":
        return finding(STRUCTURE, reason, "The frozen guidance could not be verified.",
                       certainty="SUSPECTED", **context)
    if (reason in ("JUDGES_DISAGREE", "RUBRIC_UNAVAILABLE", "NO_AUTOMATED_OBSERVATION")
            or re.fullmatch(r"JUDGE_[A-Z_]+", reason) and reason != "JUDGE_UNCERTAIN"):
        return finding(CRITERIA, reason, "The evaluation recorded a judge, rubric or observation limitation.", **context)
    if status == "FAIL" and engine == "deterministic":
        if rule.get("kind") == "required_tool" and rule["actual"]:
            return finding(RUNTIME, "TOOL_COMMAND_FAILED", "The required command did not succeed. "
                           "Its underlying cause needs corroboration.", certainty="SUSPECTED", **context)
        return finding(BEHAVIOR, "RULE_VIOLATION", rule["reason"], **context)
    if status == "FAIL" and semantic_item and context["refs"]:
        if key == "quality.plugin_instructions":
            return finding(INSTRUCTIONS, "GUIDANCE_DEFECT_UNVERIFIED", "The judge recorded a guidance violation. "
                           "Its citations do not establish missing or conflicting source instructions.",
                           certainty="SUSPECTED", **context)
        return finding(BEHAVIOR, "SEMANTIC_VIOLATION", "The judge reported a violation with verified citation locations. "
                       "Source-file causation requires separate evidence.", certainty="SUSPECTED", **context)
    return finding(UNKNOWN, "CAUSE_UNRESOLVED", "The available observation cannot establish a cause.",
                   certainty="UNKNOWN", **context)


def analyze_attempt(root, artifacts, target, saved, run, binding, row, case, requirements, dataset, final):
    replay = unified.evaluate_rules(artifacts, target, row, case, requirements, run["run_id"], binding)
    index = replay["evidence_index"]
    if saved.get("deterministic") is None:
        return [finding(UNKNOWN, "EVALUATION_NOT_COMPLETED", "STEP 7 did not record a completed decision.",
                        certainty="UNKNOWN", refs=[index] if index else [])]
    causes = []
    if json_sha256(saved["deterministic"]) != json_sha256(replay):
        causes.append(finding(UNKNOWN, "EVIDENCE_REPLAY_MISMATCH",
                              "Current Step 6 evidence did not reproduce the saved deterministic observation.",
                              refs=[index] if index else []))
    rules = {item["rule_id"]: item for item in replay["rule_results"]}
    semantic = saved.get("semantic")
    decision = unified.decision(replay, semantic, case, requirements)
    if not causes and any(saved.get(key) != decision[key] for key in
                          ("verdict", "runtime_verdict", "decision_code", "checks", "conflicts")):
        causes.append(finding(CRITERIA, "EVALUATION_DECISION_MISMATCH",
                              "The saved decision disagrees with its underlying observations.",
                              refs=[index] if index else []))
    if decision["runtime_verdict"] == "SKIPPED" and not causes:
        return []
    trusted = decision["runtime_verdict"] == "PASS" and not causes
    items = {item["assertion_id"]: item for item in semantic["criteria"] + semantic["quality_criteria"]} if semantic else {}
    contradictions = list(contradictory_rules(rules.values())) if trusted else []
    for left, right in contradictions:
        causes.append(finding(CRITERIA, "CONTRADICTORY_RULES", "Two mandatory rules require opposite results.",
                              check=left["rule_id"], related_files=[dataset], refs=[index] if index else [],
                              requirements=[link for rule in (left, right) for link in requirement_links(
                                  case, requirements, "deterministic", rule["rule_id"], rule["expected_field"])]))
        causes[-1]["conflicting_check_ids"] = [left["rule_id"], right["rule_id"]]
    for check in decision["checks"]:
        if not check["required"] or check["status"] in ("PASS", "NOT_APPLICABLE"):
            continue
        engine, key = check["engine"], check["check_id"]
        if engine != "runtime" and not trusted:
            continue
        rule = rules.get(key, {}) if engine in ("runtime", "deterministic") else {}
        linked = requirement_links(case, requirements, engine, key, rule.get("expected_field"))
        if key == "quality.plugin_instructions":
            linked = [{"requirement_id": req, "level": requirements[req]["level"], "source": requirements[req]["source"]}
                      for req in case["requirement_ids"]]
        item = items.get(key) if engine == "semantic" else None
        refs = rule.get("evidence_refs", [index] if index else [])
        if trusted and item and item["verdict"] == "FAIL":
            try:
                refs = semantic_refs(artifacts, binding, run, semantic, item)
            except (OSError, ValueError, TypeError, KeyError):
                causes.append(finding(UNKNOWN, "SEMANTIC_CITATION_INVALID", "STEP 7 citations failed revalidation.",
                                      check=key, requirements=linked, refs=refs))
                continue
        context = {"check": key, "requirements": linked, "refs": refs,
                   "related_files": [dataset] if engine in ("deterministic", "plan") else []}
        classified = classify({"category": None, **check}, rule, item if trusted else None, context)
        classified.update(engine=engine, observed_status=check["status"], expected_field=rule.get("expected_field"))
        causes.append(classified)
        ambiguous = [link for link in linked if requirements[link["requirement_id"]].get("ambiguity")]
        if trusted and check["status"] == "FAIL" and ambiguous:
            causes.append(finding(INSTRUCTIONS, "FROZEN_GUIDANCE_AMBIGUITY",
                                  "The frozen plan recorded ambiguity in a requirement associated with this failure.",
                                  certainty="SUSPECTED", check=key, requirements=ambiguous, refs=refs))
        direct = rule.get("kind") == "required_reference"
        cat_read = rule.get("kind") == "required_tool" and rule["expected"] == "cat"
        if trusted and len(linked) == 1 and (direct or cat_read) and rule["status"] == "FAIL":
            anchors = {ref["kind"]: ref for ref in [index, *refs] if ref}
            stage = next((ref for ref in rules["skill-discovered"]["evidence_refs"]
                          if ref["kind"] == "integrity_pre-launch"), None)
            if stage:
                anchors["integrity_pre-launch"] = stage
                try:
                    defects = list(broken_reference(root, artifacts, anchors, linked[0], rule))
                except (OSError, ValueError, TypeError, KeyError, IndexError):
                    defects = []
                if defects:
                    causes.remove(classified)  # The specific missing reference explains this command failure.
                    for defect, citation in defects:
                        basis = ("The frozen guidance links to a required file absent from the verified staged Skill."
                                 if direct else "The frozen guidance links to an absent file and the recorded read of "
                                 "that staged path failed with a file-not-found diagnostic.")
                        causes.append(finding(STRUCTURE, "MISSING_REQUIRED_REFERENCE", basis,
                                              check=key, requirements=linked,
                                              refs=[stage, citation] if citation else [stage], defect=defect,
                                              related_files=[dataset, defect["missing_path"]]))
    eligible = (final and trusted and saved["verdict"] == "FAIL" and decision["verdict"] == "FAIL"
                and not decision["conflicts"] and
                not any(cause["category"] in (RUNTIME, CRITERIA, UNKNOWN) for cause in causes))
    for cause in causes:
        cause["auto_repair_eligible"] = eligible and cause["defect_location"] is not None
    return causes


def analyze_evaluation(root, directory, target, evaluation_id, plan_path, approved_id):
    report = build_analysis(root, directory.parent.parent, directory.name, target, evaluation_id, plan_path, approved_id)
    result = directory / "failure-analysis.json"
    publish_run_json(result, report, os.environ.get("CODEX_API_KEY"))
    return result, 0 if report["status"] == "COMPLETED" else 2


def build_analysis(root, artifacts, analysis_id, target, evaluation_id, plan_path, approved_id):
    """Replay the diagnosis without changing preserved evidence."""
    artifact_id(evaluation_id, "evaluation-")
    report = {"schema_version": SCHEMA_VERSION, "analysis_id": analysis_id, "scope": "codex-runtime",
              "target_id": target, "evaluation_id": evaluation_id, "cases": [], "findings": [],
              "auto_repair_targets": []}
    try:
        evaluation, raw = EvidenceRef.capture(artifacts, evaluation_id, "evaluation",
                                              f"metadata/{evaluation_id}/evaluation.json")
        report["evaluation"] = asdict(evaluation)
        session = mapping(strict_json(raw))
        version(session["schema_version"])
        if (session["engine"], session["decision_policy_version"], session["evaluation_id"],
                session["target_id"], session["approved_plan_id"]) != (
                    "unified", unified.POLICY_VERSION, evaluation_id, identifier(target), approved_id):
            raise ContractError("EVALUATION_MISMATCH", "Expected a matching unified evaluation")
        plan = session["plan_ref"]
        body = PlanRef(plan["schema_version"], approved_id, plan_path.absolute(), plan["sha256"]).read()
        batch_id = artifact_id(session["batch_id"], "batch-")
        batch_ref = EvidenceRef(**session["batch"])
        if (batch_ref.run_id, batch_ref.kind, batch_ref.path, batch_ref.collection_status, batch_ref.byte_range) != (
                batch_id, "batch", f"metadata/{batch_id}/batch.json", "present", None):
            raise ContractError("BATCH_MISMATCH", "Batch reference does not match the evaluation")
        saved_batch = strict_json(batch_ref.resolve(artifacts))
        batch = read_batch_record(saved_batch)
        if (batch["batch_id"], batch["target_id"], batch["plan_ref"], body["target_id"], plan["plan_id"]) != (
                batch_id, target, plan, target, approved_id):
            raise ContractError("BATCH_MISMATCH", "Batch, target and frozen plan disagree")
        report.update(batch=asdict(batch_ref), plan_ref=plan)
        dataset = read_relative(root, body["dataset"])
        if sha256(dataset) != body["dataset_sha256"]:
            raise ContractError("DATASET_CHANGED", "Frozen dataset bytes changed")
        rows = dataset.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        requirements = {item["requirement_id"]: item for item in body["spec"]["requirements"]}
        cases = {item["test_id"]: item for item in body["cases"]}
        for saved_case, batch_case in zip(session["cases"], saved_batch["cases"], strict=True):
            test_id = saved_case["test_id"]
            case = cases[test_id]
            row = strict_json(rows[case["dataset_line"] - 1])
            if test_id != batch_case["test_id"] or test_id != row["test_id"]:
                raise ContractError("CASE_MISMATCH", "Evaluation, batch and frozen plan cases disagree")
            attempts = []
            report["cases"].append({"test_id": test_id, "dataset": body["dataset"],
                                    "dataset_line": case["dataset_line"], "attempts": attempts})
            run_ids = [artifact_id(item["run_id"]) for item in batch_case["attempts"]]
            for i, (saved, run) in enumerate(zip(saved_case["attempts"], batch_case["attempts"], strict=True)):
                if (saved["run_id"], saved["attempt_number"]) != (run_ids[i], i + 1):
                    raise ContractError("ATTEMPT_MISMATCH", "Evaluation attempt differs from its batch")
                binding = {"batch_id": batch_id, "attempt": i + 1, "plan_ref": plan,
                           "first_run_id": run_ids[0], "previous_run_id": run_ids[i - 1] if i else None}
                observation = {"run_id": run_ids[i], "test_id": test_id,
                               "step6_verdict": run.get("step6_verdict", run["verdict"])}
                final = i == len(run_ids) - 1
                findings = analyze_attempt(root, artifacts, target, saved, observation, binding, row, case,
                                           requirements, body["dataset"], final)
                attempts.append({"run_id": run_ids[i], "verdict": saved["verdict"], "final": final,
                                 "findings": findings})
        if session.get("error") or session["status"] == "INTERRUPTED":
            report["findings"].append(finding(CRITERIA, "EVALUATION_INCOMPLETE",
                                              "The unified evaluation recorded a session error or interruption.",
                                              refs=[report["evaluation"], report["batch"]]))
        report["status"] = "INCOMPLETE" if report["findings"] else "COMPLETED"
    except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
        report["status"] = "ERROR"
        report["findings"].append(finding(UNKNOWN, getattr(error, "code", "INVALID_ANALYSIS_INPUT"),
                                          "The preserved evaluation, batch or plan could not be validated.",
                                          refs=[report[key] for key in ("evaluation", "batch") if key in report]))
    for case in report["cases"]:
        for attempt in case["attempts"]:
            for cause in attempt["findings"]:
                cause["auto_repair_eligible"] = cause["auto_repair_eligible"] and report["status"] == "COMPLETED"
                if cause["auto_repair_eligible"]:
                    report["auto_repair_targets"].append({"test_id": case["test_id"], "run_id": attempt["run_id"],
                                                          "check_id": cause["check_id"], **cause["defect_location"]})
    return report
