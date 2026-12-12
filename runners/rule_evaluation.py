"""Deterministic evaluation of a dataset case against preserved Codex runtime evidence."""

from dataclasses import asdict, dataclass
import re

from . import qa_evidence as qa
from .attempt_evidence import REQUIRED_REFS, locations
from .contracts import DIGEST, SCHEMA_VERSION, Axis, ContractError, identifier, require_fields, strict_json, version
from .historical import EvidenceRef, mapping
from .integrity import UNKNOWN, json_sha256, sha256


@dataclass(frozen=True)
class Rule:
    rule_id: str
    kind: str
    expected: object
    required: bool = True
    expected_field: str | None = None


# These gates apply to every evaluation. Dataset rules add case-specific requirements.
GATES = (
    Rule("runtime-completed", Axis.CLI, "completed"),
    Rule("skill-discovered", Axis.DISCOVERY, "PASS"),
    Rule("skill-injected", Axis.INJECTION, "PASS"),
    Rule("original-integrity", Axis.ORIGINAL, "PASS"),
    Rule("execution-integrity", Axis.EXECUTION, "PASS"),
    Rule("evidence-completeness", Axis.EVIDENCE, (*REQUIRED_REFS, "execution", "index")),
    Rule("final-response", Axis.RESPONSE, "matches_terminal_message"),
)
TEXT_RULES = ("response_contains", "response_excludes")
TOOL_RULES = ("required_tool", "forbidden_tool")
RESPONSE_RULES = (*TEXT_RULES, "response_sections", "response_schema", "response_format")
EVIDENCE_KINDS = {*locations("run", "batch"), "index", "execution"}
REFERENCE_PATH = re.compile(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.md")


def case_rules(expected, required_tools=(), *, optional_tools=(), advisory_fields=()):
    """Compile STEP 6 fields and optional expected.rules in stable dataset order."""
    rules = [
        Rule(f"legacy-{field}-{number}", field, value, field not in advisory_fields, field)
        for field in TEXT_RULES
        for number, value in enumerate(expected.get(field, ()), start=1)
    ]
    for field in ("response_sections", "response_schema"):
        if expected.get(field):
            rules.append(Rule(f"legacy-{field}", field, expected[field], field not in advisory_fields, field))
    for kind, tools in (("required_tool", required_tools), ("forbidden_tool", expected.get("forbidden_tools", ()))):
        field = "forbidden_tools" if kind == "forbidden_tool" else None
        rules.extend(Rule(f"legacy-{kind}-{tool}", kind, tool, field not in advisory_fields, field)
                     for tool in tools)
    rules.extend(Rule(f"legacy-optional_tool-{tool}", "optional_tool", tool, False)
                 for tool in optional_tools)
    declared = expected.get("rules", [])
    if not isinstance(declared, list) or "rules" in expected and not declared:
        raise ValueError("expected.rules must be a nonempty list when declared")
    used = {rule.rule_id for rule in (*GATES, *rules)}
    for record in declared:
        require_fields(record, ("rule_id", "kind", "expected"), ("required",))
        required = record.get("required", True)
        if type(required) is not bool:
            raise ContractError("INVALID_RULE", "Rule required flag must be boolean")
        rule = Rule(identifier(record["rule_id"]), record["kind"], record["expected"], required, "rules")
        if rule.rule_id in used:
            raise ContractError("DUPLICATE_ID", rule.rule_id)
        validate_rule(rule)
        used.add(rule.rule_id)
        rules.append(rule)
    return tuple(rules)


def validate_rule(rule):
    kind, value = rule.kind, rule.expected
    if kind == "response_schema":
        qa.validate_response_schema(value)
        return
    if kind == "response_sections":
        valid = isinstance(value, list) and bool(value) and all(
            isinstance(section, str) and section.strip() for section in value
        )
    elif kind in TEXT_RULES:
        valid = isinstance(value, str) and bool(value.strip())
    elif kind in TOOL_RULES:
        valid = isinstance(value, str) and bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value))
    elif kind == "response_format":
        valid = value in ("json", "single_line")
    elif kind == "required_evidence":
        valid = isinstance(value, str) and value in EVIDENCE_KINDS
    elif kind == "required_reference":
        valid = isinstance(value, str) and bool(REFERENCE_PATH.fullmatch(value)) and value != "SKILL.md"
    else:
        valid = False
    if not valid:
        raise ContractError("INVALID_RULE", rule.rule_id)


class AttemptEvidence:
    def __init__(self, root, run_id):
        self.root = root
        self.run_id = identifier(run_id)
        self.refs, self.data, self.states = {}, {}, {}
        prefix = f"metadata/{run_id}"
        for kind, name in (("index", "evidence-index.json"), ("execution", "run_metadata.json")):
            try:
                ref, raw = EvidenceRef.capture(root, run_id, kind, f"{prefix}/{name}", optional=True)
                self.store(ref, raw)
            except ContractError:
                self.states[kind] = "invalid"
        self.index = self.record("index")
        self.execution = self.record("execution")
        if self.index:
            self.load_index()

    def store(self, ref, raw):
        self.refs[ref.kind] = asdict(ref)
        self.states[ref.kind] = ref.collection_status
        if ref.collection_status == "present" and ref.kind in {
            "execution", "index", "events", "profile", "response", "telemetry", "preflight",
            "integrity_before", "integrity_pre-launch", "integrity_process-exit", "integrity_end",
        }:
            self.data[ref.kind] = raw

    def record(self, kind):
        def parse(raw):
            record = mapping(strict_json(raw))
            if not record:
                raise ValueError("Empty record")
            return record

        return self.decode(kind, parse) or {}

    def decode(self, kind, parse):
        if kind in self.data:
            try:
                return parse(self.data[kind])
            except (TypeError, ValueError, KeyError):
                self.states[kind] = "invalid"
                self.data.pop(kind)
        return None

    def load_index(self):
        try:
            version(self.index["schema_version"])
            if self.index["run_id"] != self.run_id:
                raise ValueError("Wrong attempt")
            batch = self.index["batch_id"]
            if batch is not None:
                identifier(batch)
            refs = mapping(self.index["refs"])
        except (ValueError, KeyError):
            self.states["index"] = "invalid"
            self.index = {}
            return
        preflight = refs.get("preflight")
        attempt_preflight = (isinstance(preflight, dict)
                             and preflight.get("path") == f"metadata/{self.run_id}/preflight.json")
        for kind, path in locations(self.run_id, batch, attempt_preflight=attempt_preflight).items():
            if kind not in refs:
                continue
            try:
                record = mapping(refs[kind]).copy()
                record.pop("verification_status", None)
                ref = EvidenceRef(**record)
                if (ref.run_id, ref.kind, ref.path, ref.byte_range) != (self.run_id, kind, path, None):
                    raise ValueError("Reference outside the attempt")
                self.refs[kind] = asdict(ref)
                self.store(ref, ref.resolve(self.root))
            except ContractError as error:
                if isinstance(error.__cause__, FileNotFoundError):
                    self.states[kind] = "missing"
                else:
                    self.states[kind] = "invalid"
            except (TypeError, ValueError):
                self.states[kind] = "invalid"

    def state(self, kind):
        return self.states.get(kind, "missing")

    def result(self, rule, status, actual, reason, kinds, category=None):
        return {
            "rule_id": rule.rule_id, "status": status, "expected": rule.expected, "actual": actual,
            "reason": reason, "evidence_refs": [self.refs[kind] for kind in kinds if kind in self.refs],
            "category": category, "required": rule.required, "kind": rule.kind, "expected_field": rule.expected_field,
        }

    def unavailable(self, rule, kinds, reason="Required observation is unavailable"):
        invalid = any(self.state(kind) == "invalid" for kind in kinds)
        return self.result(rule, "INCONCLUSIVE", UNKNOWN, reason, kinds,
                           "EVIDENCE_INVALID" if invalid else "EVIDENCE_MISSING")


def object_field(record, name):
    value = record.get(name)
    return value if isinstance(value, dict) else {}


def telemetry_rows(raw):
    rows = strict_json(raw)
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or any(row.get(key) is not None and not isinstance(row[key], str)
                                         for key in ("status", "model_slug"))
        for row in rows
    ):
        raise ValueError("Malformed telemetry")
    return rows


def binding(evidence, target, case):
    profile = evidence.record("profile")
    execution, index = evidence.execution, evidence.index
    settings = object_field(profile, "settings")
    skill = settings.get("skill_name")
    if profile and (
        type(profile.get("schema_version")) is not int or profile["schema_version"] != SCHEMA_VERSION
        or not isinstance(skill, str) or not skill
        or settings.get("runtime_engine") != "codex-cli"
        or not isinstance(settings.get("required_tools"), list)
        or profile.get("settings_sha256") != json_sha256(settings)
        or profile.get("run_id") != evidence.run_id
        or any(profile.get(key) != index.get(key) for key in ("batch_id", "attempt"))
    ):
        evidence.states["profile"] = "invalid"
    if execution and (
        execution.get("run_id") != evidence.run_id
        or index and any(execution.get(key) != index.get(key) for key in ("batch_id", "attempt"))
        or profile and any(execution.get(key) != profile.get(key) for key in ("test_id", "target_id"))
    ):
        evidence.states["execution"] = "invalid"
    identity = profile if evidence.state("profile") == "present" else (
        execution if evidence.state("execution") == "present" else {}
    )
    expected = case["expected"]
    if identity and ((identity.get("target_id"), identity.get("test_id")) != (target, case["test_id"])
                     or case.get("target_id", target) != target
                     or profile and case.get("skill_name", skill) != skill):
        raise ContractError("CASE_MISMATCH", "Selected case differs from the attempt identity")
    before = evidence.record("integrity_before")
    recorded = object_field(before, "case")
    digests = tuple(recorded.get(key) for key in ("expected_sha256", "input_sha256", "stdin_sha256"))
    if before and before.get("run_id") != evidence.run_id:
        evidence.states["integrity_before"] = "invalid"
    elif all(isinstance(digest, str) and DIGEST.fullmatch(digest) for digest in digests) and (
        skill and evidence.state("profile") == "present"
    ):
        prompt = f"${skill}\n\n{case['input']}".encode("utf-8")
        if digests != (
            json_sha256(expected), sha256(case["input"].encode("utf-8")), sha256(prompt)
        ) or tuple(settings.get("required_tools", ())) != tuple(case.get("required_tools", ())):
            raise ContractError("CASE_MISMATCH", "Input, expectations or required tools differ from the preserved run")
    else:
        if evidence.state("integrity_before") == "present":
            evidence.states["integrity_before"] = "partial"
    return settings if evidence.state("profile") == "present" else {}


def runtime_result(evidence, rule, checks):
    execution = evidence.execution
    result = object_field(evidence.index, "result")
    kinds = ("execution", "index", "events", "profile", "integrity_process-exit", "integrity_end")
    status = result.get("execution_status", UNKNOWN)
    categories = result.get("error_categories")
    categories = [item for item in categories if isinstance(item, str)] if isinstance(categories, list) else []
    if any(evidence.state(kind) != "present" for kind in ("execution", "index", "profile")) or not result:
        return evidence.unavailable(rule, kinds)
    if any(execution.get(key) != result.get(key)
           for key in ("execution_status", "exit_code", "termination_confirmed")):
        return evidence.result(rule, "INCONCLUSIVE", UNKNOWN, "Execution records disagree", kinds, "EVIDENCE_INVALID")
    observed = {
        "execution_status": status, "exit_code": result.get("exit_code"),
        "launch_attempted": execution.get("launch_attempted"),
        "termination_confirmed": result.get("termination_confirmed"),
        "turn_completed": checks[Axis.CLI] == "PASS" if evidence.state("events") == "present" else UNKNOWN,
    }
    if result.get("qa_verdict") == "SKIPPED" and execution.get("launch_attempted") is False:
        return evidence.result(rule, "NOT_APPLICABLE", observed, "Case was skipped", kinds)
    if not isinstance(status, str) or status == UNKNOWN:
        return evidence.unavailable(rule, kinds, "Runtime status was unobserved")
    if status in qa.HOST_BLOCKERS or status == "not_run" and result.get("qa_verdict") == "BLOCKED":
        known = {"AUTH", "POWERSHELL_INIT", "SKILL_DISCOVERY", "RUNTIME_ENV"}
        category = qa.HOST_CATEGORIES.get(status, next((item for item in categories if item in known), "RUNTIME_ENV"))
        return evidence.result(rule, "BLOCKED", observed, "Runtime or preflight was blocked", kinds, category)
    if status not in ("exited_zero", "not_run"):
        category = "INTEGRITY" if status == "integrity_failed" else "RUNTIME_ENV"
        return evidence.result(rule, "FAIL", observed, "Runtime did not complete successfully", kinds, category)
    if checks[Axis.TRACE_SCHEMA] == "FAIL" or "TRACE_SCHEMA" in categories or evidence.index.get("trace_errors"):
        return evidence.result(rule, "INCONCLUSIVE", observed, "Trace is malformed or out of order", kinds,
                               "EVIDENCE_INVALID")
    process_exit = evidence.record("integrity_process-exit")
    if any(evidence.state(kind) != "present" for kind in ("events", "integrity_process-exit", "integrity_end")):
        return evidence.unavailable(rule, kinds)
    if process_exit.get("run_id") != evidence.run_id or any(
        process_exit.get(key) != result.get(key) for key in ("exit_code", "process_started", "termination_confirmed")
    ):
        return evidence.result(rule, "INCONCLUSIVE", observed, "Process exit checkpoint disagrees with the index",
                               kinds, "EVIDENCE_INVALID")
    code = result.get("exit_code")
    if (not observed["turn_completed"] or type(code) is not int or code != 0
            or execution.get("launch_attempted") is not True or result.get("process_started") is not True
            or result.get("termination_confirmed") is not True):
        return evidence.result(rule, "INCONCLUSIVE", observed, "Successful launch and completion are unconfirmed",
                               kinds, "EVIDENCE_MISSING")
    return evidence.result(rule, "PASS", observed, "Child completion and terminal event agree", kinds)


def skill_results(evidence, checks):
    _, discovery, injection, *_ = GATES
    kinds = ("index", "profile", "preflight", "integrity_pre-launch")
    preflight = object_field(evidence.record("preflight"), "skill_discovery")
    staged = evidence.record("integrity_pre-launch")
    indexed = object_field(evidence.index, "skill_discovery")
    observed = preflight.get("status", UNKNOWN)
    if any(evidence.state(kind) != "present" for kind in kinds[:3]) or observed == UNKNOWN:
        found = evidence.unavailable(discovery, kinds, "Skill discovery was unobserved")
    elif observed != indexed.get("status"):
        found = evidence.result(discovery, "INCONCLUSIVE", UNKNOWN, "Discovery records disagree", kinds,
                                "EVIDENCE_INVALID")
    elif observed in ("BLOCKED", "FAIL"):
        found = evidence.result(discovery, "BLOCKED", observed, "Preflight could not discover the staged Skill",
                                kinds, "SKILL_DISCOVERY")
    elif (observed == "PASS" and preflight.get("staged_skill_found") is True
          and type(preflight.get("listed_count")) is int and preflight["listed_count"] == 1
          and type(preflight.get("error_count")) is int and preflight["error_count"] == 0
          and staged.get("run_id") == evidence.run_id and object_field(staged, "workspace").get("status") == "PASS"
          and indexed.get("staging_status") == "PASS"):
        found = evidence.result(discovery, "PASS", observed, "Preflight discovered the verified staged Skill", kinds)
    else:
        found = evidence.unavailable(discovery, kinds, "Staged Skill discovery could not be confirmed")
    kinds = ("profile", "telemetry", "index")
    status = checks[Axis.INJECTION]
    if status == "PASS":
        injected = evidence.result(injection, status, status, "Explicit injection succeeded", kinds)
    elif status == "FAIL":
        injected = evidence.result(injection, status, status, "Telemetry recorded an explicit injection error",
                                   kinds, "SKILL_INJECTION")
    else:
        injected = (evidence.result(injection, "INCONCLUSIVE", status, "Explicit injection telemetry conflicts",
                                    kinds, "SKILL_INJECTION_CONFLICT") if status == "INCONCLUSIVE" else
                    evidence.unavailable(injection, kinds, "Explicit injection was unobserved"))
    return found, injected


def integrity_results(evidence):
    terminal = evidence.record("integrity_end")
    if terminal and (terminal.get("run_id") != evidence.run_id or any(
        terminal.get(key) != evidence.execution.get(key)
        for key in ("execution_status", "exit_code", "launch_attempted", "termination_confirmed")
    )):
        evidence.states["integrity_end"] = "invalid"
    integrity = object_field(terminal, "integrity")
    indexed = object_field(evidence.index, "integrity")
    kinds = ("execution", "index", "integrity_end")
    for rule in GATES[3:5]:
        actual = integrity.get(rule.kind, UNKNOWN)
        if actual == UNKNOWN or any(evidence.state(kind) != "present" for kind in kinds):
            yield evidence.unavailable(rule, kinds)
        elif actual != indexed.get(rule.kind) or actual != object_field(evidence.execution, "integrity").get(rule.kind):
            yield evidence.result(rule, "INCONCLUSIVE", UNKNOWN, "Integrity records disagree", kinds,
                                  "EVIDENCE_INVALID")
        elif actual in ("PASS", "FAIL"):
            yield evidence.result(rule, actual, actual, "RunIntegrity terminal observation", kinds,
                                  "INTEGRITY" if actual == "FAIL" else None)
        else:
            yield evidence.unavailable(rule, kinds, "RunIntegrity did not establish this observation")


def required_evidence(evidence, rule, kinds):
    actual = {kind: evidence.state(kind) for kind in kinds}
    if all(state == "present" for state in actual.values()):
        return evidence.result(rule, "PASS", actual, "All required references resolved", kinds)
    category = "EVIDENCE_INVALID" if "invalid" in actual.values() else "EVIDENCE_MISSING"
    return evidence.result(rule, "INCONCLUSIVE", actual, "Required evidence is missing, partial or invalid",
                           kinds, category)


def response_result(evidence, rule, response):
    kinds = ("response", "events")
    kind, expected = rule.kind, rule.expected
    if kind in TEXT_RULES:
        actual = expected in response
        passed = actual == (kind == "response_contains")
    elif kind == "response_sections":
        observed = qa.headings(response)
        passed = observed == tuple(expected)
        actual = {"heading_count": len(observed), "exact_order_and_titles": passed}
    elif kind == "response_format" and expected == "single_line":
        actual = {"line_count": len(response.splitlines())}
        passed = actual["line_count"] == 1
    else:
        try:
            value = strict_json(response)
        except ValueError:
            actual, passed = {"valid_json": False}, False
        else:
            passed = kind != "response_schema" or qa.matches_schema(value, expected)
            actual = {"valid_json": True, "json_type": type(value).__name__}
    return evidence.result(rule, "PASS" if passed else "FAIL", actual,
                           "Response matched the rule" if passed else "Response violated the rule",
                           kinds, None if passed else "PLUGIN_INSTRUCTION")


def behavioral_result(evidence, rule, assessment, response, trusted):
    if rule.kind == "required_reference":
        kinds = ("profile", "integrity_pre-launch")
        stage = object_field(evidence.record("integrity_pre-launch"), "workspace")
        settings = object_field(evidence.record("profile"), "settings")
        skill = settings.get("skill_name")
        files = stage.get("files")
        if not trusted or not isinstance(skill, str) or not isinstance(files, dict):
            return evidence.unavailable(rule, kinds, "The verified staged Skill manifest is unavailable")
        path = f".agents/skills/{skill}/{rule.expected}"
        present = path in files
        return evidence.result(rule, "PASS" if present else "FAIL", {"path": path, "present": present},
                               "Staged reference is present" if present else "Required staged reference is missing",
                               kinds, None if present else "PLUGIN_REFERENCE")
    kinds = ("response", "events") if rule.kind in RESPONSE_RULES else ("events", "profile")
    if not trusted:
        return evidence.result(rule, "INCONCLUSIVE", UNKNOWN, "Required execution checks did not pass", kinds)
    if rule.kind in RESPONSE_RULES:
        return response_result(evidence, rule, response)
    commands = [item for item in assessment["command_executions"] if item["tool"] == rule.expected]
    actual = [{key: item[key] for key in ("status", "exit_code", "trace_line", "host_error")} for item in commands]
    if rule.kind == "optional_tool" and not commands:
        return evidence.result(rule, "NOT_APPLICABLE", actual, "Optional tool was not invoked", kinds)
    status = (qa.tool_status(commands, True) if commands else "FAIL") if rule.kind != "forbidden_tool" else (
        "FAIL" if any(not item["host_error"] for item in commands) else "PASS"
    )
    if status == "BLOCKED":
        return evidence.result(rule, status, actual, "Required tool hit a runtime environment error",
                               kinds, "POWERSHELL_INIT")
    if status == UNKNOWN:
        return evidence.unavailable(rule, kinds, "Command completion was unobserved")
    return evidence.result(rule, status, actual, "Tool rule matched" if status == "PASS" else "Tool rule was violated",
                           kinds, "PLUGIN_INSTRUCTION" if status == "FAIL" else None)


def final_response(evidence, rule, checks):
    kinds = ("events", "response")
    if any(evidence.state(kind) != "present" for kind in kinds):
        return evidence.unavailable(rule, kinds)
    if checks[Axis.RESPONSE] == "PASS" and checks[Axis.TRACE_SCHEMA] == "PASS":
        return evidence.result(rule, "PASS", "matches_terminal_message", "Response agrees with the trace", kinds)
    return evidence.unavailable(rule, kinds, "Final response and completed trace could not be matched")


def evaluate_run(root, run_id, target, case, *, expected_attempt=None, advisory_fields=()):
    """Read the indexed attempt, without launching Codex or modifying the captured evidence."""
    from .codex_runner import parse_events

    rules = case_rules(case["expected"], case.get("required_tools", ()), advisory_fields=advisory_fields,
                       optional_tools=case.get("optional_tools", ()) if expected_attempt is not None else ())
    evidence = AttemptEvidence(root, run_id)
    settings = binding(evidence, target, case)
    response = evidence.decode("response", lambda raw: raw.decode("utf-8"))
    events, errors = parse_events(evidence.data.get("events", b""))
    rows = evidence.decode("telemetry", telemetry_rows) or []
    loading, _ = qa.skill_injection(rows, settings["skill_name"]) if settings else (UNKNOWN, UNKNOWN)
    result = object_field(evidence.index, "result")
    status = result.get("execution_status")
    assessment = qa.evaluate(
        [event for _, event in events], status if isinstance(status, str) else UNKNOWN, loading, response, (),
        settings.get("platform") == "win32", trace_errors=errors, cli_exit_code=result.get("exit_code"),
    )
    integrity = list(integrity_results(evidence))
    runtime = runtime_result(evidence, GATES[0], assessment["checks"])
    evidence_gate, response_gate = GATES[-2:]
    required = required_evidence(evidence, evidence_gate, evidence_gate.expected)
    run_integrity = object_field(evidence.index, "integrity").get(Axis.EVIDENCE)
    if required["status"] == "PASS" and (run_integrity != "PASS" or evidence.index.get("collection_status") != "PASS"):
        required = evidence.unavailable(evidence_gate, evidence_gate.expected,
                                        "RunIntegrity reported incomplete execution evidence")
    results = [runtime, *skill_results(evidence, assessment["checks"]), *integrity, required,
               final_response(evidence, response_gate, assessment["checks"])]
    if expected_attempt is not None:
        profile = evidence.record("profile")
        fields = ("batch_id", "attempt", "first_run_id", "previous_run_id")
        identity = Rule("attempt-binding", "attempt_binding", "Matches frozen plan and batch attempt")
        kinds = ("index", "profile")
        if any(evidence.state(kind) != "present" for kind in kinds):
            results.append(evidence.unavailable(identity, kinds))
        elif (any(record.get(key) != expected_attempt[key] for record in (profile, evidence.index) for key in fields)
              or type(evidence.index.get("attempt")) is not int
              or profile.get("plan_ref") != expected_attempt["plan_ref"]
              or (result.get("qa_verdict") == "SKIPPED") != bool(case.get("skip_reason"))
              or (profile.get("test_id"), profile.get("target_id")) != (case["test_id"], target)):
            results.append(evidence.result(identity, "INCONCLUSIVE", UNKNOWN, "Attempt binding does not match",
                                           kinds, "EVIDENCE_INVALID"))
        else:
            results.append(evidence.result(identity, "PASS", evidence.index["attempt"], "Attempt binding verified",
                                           kinds))
    runtime_gates = list(results)
    results.extend(required_evidence(evidence, rule, (rule.expected,))
                   for rule in rules if rule.kind == "required_evidence")
    prerequisites = runtime_gates if expected_attempt is not None else [item for item in results if item["required"]]
    trusted = all(item["status"] == "PASS" for item in prerequisites)
    injection_failed = all(item["status"] == "PASS" or item["category"] == "SKILL_INJECTION"
                           for item in prerequisites) and not trusted
    results.extend(behavioral_result(evidence, rule, assessment, response, trusted)
                   for rule in rules if rule.kind != "required_evidence")
    categories = list(dict.fromkeys(item["category"] for item in results if item["category"]))
    required_categories = {item["category"] for item in results if item["required"]}
    statuses = {item["status"] for item in results if item["required"]}
    verdict = (
        "SKIPPED" if runtime["status"] == "NOT_APPLICABLE" else
        "ERROR" if "INTEGRITY" in required_categories or "EVIDENCE_INVALID" in required_categories
                   or (runtime["status"], runtime["category"]) == ("FAIL", "RUNTIME_ENV") else
        "BLOCKED" if "BLOCKED" in statuses else
        "FAIL" if (trusted and "FAIL" in statuses) or injection_failed else
        "INCONCLUSIVE" if "INCONCLUSIVE" in statuses else "PASS"
    )
    return {
        "schema_version": SCHEMA_VERSION, "run_id": run_id, "target_id": target, "test_id": case["test_id"],
        "verdict": verdict, "error_categories": categories,
        "plugin_function": verdict if trusted and verdict in ("PASS", "FAIL") else UNKNOWN,
        "rule_results": results, "runtime_gate_ids": [item["rule_id"] for item in runtime_gates],
        "evidence_index": evidence.refs.get("index"),
    }
