"""Trusted workflow controller. Host data never selects a transition."""

from dataclasses import dataclass
from functools import wraps
from pathlib import Path
import time
from uuid import uuid4

from runners.contracts import ContractError, strict_json
from runners.integrity import json_sha256

from .artifacts import ArtifactStore
from .contracts import DIGEST, binding_hash, check_type, require, require_fields, validate_request, validate_result, validate_usage
from .definitions import Definitions, EXECUTIONS, REPOSITORY
from .state import StateStore, encoded
from .loop_decisions import RepairAssessment, repair_progress


EXECUTION_LIMIT = {"runtime": "max_runtime_launches", "judge": "max_judge_attempts",
                   "repair_proposal": "max_repair_proposal_attempts"}
RETRY_EVENTS = {"run": "RETRY_RUNTIME", "evaluate_judge": "RETRY_JUDGE", "repair_propose": "RETRY_PROPOSAL"}
TRANSIENT = {"START_UNAVAILABLE", "RATE_LIMIT", "TRANSIENT_RUNTIME_ERROR"}
HALT_EVENTS = {"BUDGET_EXHAUSTED": "BUDGET_EXHAUSTED", "EVIDENCE_CHANGED": "INTEGRITY_VIOLATION",
               "CLOCK_UNCERTAIN": "ENVIRONMENT_BLOCKED", "USAGE_NOT_OBSERVABLE": "DEPENDENCY_BLOCKED"}


def halt_on_rejected_work(operation):
    @wraps(operation)
    def guarded(self, workflow_id, revision, *args, **kwargs):
        try:
            return operation(self, workflow_id, revision, *args, **kwargs)
        except ContractError as error:
            event = HALT_EVENTS.get(error.code)
            if event:
                self._halt_current(workflow_id, revision, event, reason=error.code)
            raise
    return guarded


@dataclass(frozen=True)
class VerifiedOutcome:
    """Returned only by a controller-installed, command-specific verifier."""

    event: str
    result: dict
    facts: frozenset[str] = frozenset()
    identity_sha256: str | None = None
    unrun_cases: frozenset[str] = frozenset()
    required_failures: frozenset[tuple[str, str, str]] | None = None
    repair_assessment: RepairAssessment | None = None


class Controller:
    def __init__(self, directory, *, definitions=None, read_roots=None, verifiers=None, clock=time.time, secret_values=()):
        directory = Path(directory).resolve()
        private_repo_root = REPOSITORY / "v2" / ".local"
        require(not directory.is_relative_to(REPOSITORY) or directory.is_relative_to(private_repo_root), "INVALID_ROOT",
                "V2 storage must be outside V1 or under v2/.local")
        self.defs = definitions or Definitions.load()
        self.artifacts = ArtifactStore(directory / "artifacts", read_roots=read_roots, secret_values=secret_values)
        self.state = StateStore(directory / "state")
        from .scripts.registration import verify_registration
        from .scripts.plan import verify_plan
        from .scripts.evaluation import verify_combination, verify_judge, verify_rules, verify_runtime

        self.verifiers = {"qa.target.register": verify_registration, "qa.plan.freeze": verify_plan,
                          "qa.runtime.run": verify_runtime, "qa.evidence.rules": verify_rules,
                          "qa.judge.evaluate": verify_judge, "qa.outcome.combine": verify_combination} | (verifiers or {})
        require(self.verifiers.keys() <= self.defs.commands.keys(), "COMMAND_UNSUPPORTED")
        self.clock = clock
        self._clock_anchor = (time.time(), time.monotonic()) if clock is time.time else None

    def open_campaign(self, campaign_id, scope_key, target_id, *, caps=None):
        """Bind an operator-approved campaign identity; never reset an existing ledger."""
        for value in (campaign_id, scope_key, target_id):
            check_type(value, "id")
        caps = dict(caps or {})
        policy = self.defs.policy["budget"]
        for key, value in caps.items():
            require(key.startswith("max_") and key in policy and type(value) is int and value >= 0
                    and (policy[key] is None or value <= policy[key]), "INVALID_POLICY")
        require(caps.get("max_elapsed_seconds", policy["max_elapsed_seconds"]) > policy["cleanup_reserve_seconds"], "INVALID_POLICY")
        with self.state.transaction() as db:
            row = db.execute("SELECT id, data FROM campaigns WHERE id=? OR scope_key=?", (campaign_id, scope_key)).fetchone()
            if row:
                record = strict_json(row[1])
                require(row[0] == campaign_id and record["scope_key"] == scope_key and record["target_id"] == target_id
                        and record["definitions"] == self.defs.digest and record["caps"] == caps, "BINDING_CHANGED")
                return record
            now = self._now()
            record = {"id": campaign_id, "scope_key": scope_key, "target_id": target_id, "created": now,
                      "last_clock": now, "definitions": self.defs.digest, "counters": {}, "caps": caps, "identities": {}}
            self._safe(record)
            db.execute("INSERT INTO campaigns VALUES (?, ?, ?)", (campaign_id, scope_key, encoded(record)))
            return record

    def open_workflow(self, campaign_id, workflow_id, entry_key, command, mode):
        for value in (workflow_id, entry_key):
            check_type(value, "id")
        require(isinstance(command, str) and mode in self.defs.workflow["entry_commands"].get(command, ()),
                "COMMAND_UNSUPPORTED")
        with self.state.transaction() as db:
            campaign = self._campaign(db, campaign_id)
            row = db.execute("SELECT id, data FROM workflows WHERE id=? OR (campaign=? AND entry_key=?)",
                             (workflow_id, campaign_id, entry_key)).fetchone()
            if row:
                flow = strict_json(row[1])
                require(row[0] == workflow_id and (flow["campaign"], flow["entry_key"], flow["command"], flow["mode"])
                        == (campaign_id, entry_key, command, mode), "BINDING_CHANGED")
                return self._snapshot(db, flow)
            self._time(campaign)
            self._charge(campaign, "workflows", self.defs.policy["budget"]["max_tasks"])
            flow = {"id": workflow_id, "campaign": campaign_id, "entry_key": entry_key, "command": command, "mode": mode,
                    "node": self.defs.workflow["initial"], "status": "RUNNING", "candidate_status": "ABSENT",
                    "revision": 0, "cursor": None, "disposition": None, "origin": None, "review_return": None,
                    "task_slots": {}, "active_task": None, "retry_grant": None}
            self._safe(flow)
            db.execute("INSERT INTO workflows VALUES (?, ?, ?, ?)", (workflow_id, campaign_id, entry_key, encoded(flow)))
            return self._save(db, flow, campaign, "WORKFLOW_ADMITTED")

    def snapshot(self, workflow_id):
        with self.state.transaction() as db:
            return self._snapshot(db, self._flow(db, workflow_id))

    def approve_task(self, workflow_id, request):
        """Controller-only attestation of a scope already approved by an operator."""
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            require(request["workflow_id"] == workflow_id, "BINDING_CHANGED")
            self.defs.command(request["command_id"], request["command_revision"])
            body = {"workflow_id": workflow_id, "purpose": "task", "subject": binding_hash(request, for_approval=True)}
            return self._approve(db, flow, body)

    def approve_resume(self, workflow_id, checkpoint, evidence_ref):
        """Attest the blocker change; the host cannot mint this attestation."""
        self.artifacts.read(evidence_ref)
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            require(flow["node"] in self.defs.workflow["suspended"], "INVALID_TRANSITION")
            require(self.state.check_history(db, flow, full=True) == checkpoint, "CHECKPOINT_CHANGED")
            return self._approve(db, flow, {"workflow_id": workflow_id, "purpose": "resume",
                                           "checkpoint": checkpoint, "evidence_ref": evidence_ref})

    @halt_on_rejected_work
    def register_task(self, workflow_id, revision, slot, request):
        check_type(slot, "id")
        command = validate_request(request, self.defs)
        self._safe(request)
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            campaign = self._campaign(db, flow["campaign"])
            require(request.get("workflow_id") == workflow_id and request["scope"]["target_id"] == campaign["target_id"],
                    "BINDING_CHANGED")
            existing = db.execute("SELECT data FROM tasks WHERE id=? OR (workflow=? AND slot=?)",
                                  (request["task_id"], workflow_id, slot)).fetchall()
            if existing:
                old = strict_json(existing[0][0])
                require(len(existing) == 1 and old["request"]["task_id"] == request["task_id"] and old["slot"] == slot
                        and old["request"]["binding_sha256"] == request["binding_sha256"], "BINDING_CHANGED")
                if old["result_ref"]:
                    self.artifacts.verify_references(self.artifacts.read_json(old["result_ref"]))
                return self._task_view(old, created=False)
            self._revision(flow, revision)
            require(flow["status"] == "RUNNING", "INVALID_TRANSITION")
            node = self.defs.nodes[flow["node"]]
            parent_id = request.get("parent_task_id")
            if parent_id:
                parent = self._task(db, parent_id)
                self._active(flow, parent)
                require(request["command_id"] in self.defs.workflow["child_dispatch"].get(parent["request"]["command_id"], []),
                        "COMMAND_UNSUPPORTED")
                if parent["request"]["inputs"].get("phase") == "plan":
                    require(request["command_id"] == "qa.evidence.import", "POLICY_BLOCKED")
            else:
                require(node.get("command") == request["command_id"] and flow["active_task"] is None, "INVALID_TRANSITION")
                require("phase" not in node or node["phase"] == request["inputs"].get("phase"), "INVALID_TRANSITION")
                stage_slot = f'{flow["node"]}:{slot}'
                require(stage_slot not in flow["task_slots"], "DUPLICATE_TASK")
                flow["task_slots"][stage_slot] = request["task_id"]
                flow["active_task"] = request["task_id"]
            self.artifacts.verify_references(request)
            inputs = request["inputs"]
            if request["command_id"] == "qa.plan.freeze" and "registration_ref" in flow:
                require(inputs["registration_ref"] == flow["registration_ref"], "BINDING_CHANGED")
            if "plan_ref" in inputs and "plan_ref" in flow and not request["command_id"] == "qa.workflow.resume":
                require(inputs["plan_ref"] == flow["plan_ref"], "PLAN_CHANGED")
            if "verified_batch_ref" in flow and request["command_id"] == "qa.evidence.rules":
                batch = self.artifacts.read_json(flow["verified_batch_ref"])
                entry = batch["cases"].get(inputs["test_id"])
                require(entry and entry["observation_ref"] == inputs["evidence_index_ref"]
                        and entry["run_id"] == inputs["run_id"], "BINDING_CHANGED")
                if flow["node"] == "judge_resolution":
                    require(inputs.get("review_ref") == flow.get("judge_review_ref") and "review_ref" in inputs,
                            "EVIDENCE_UNAVAILABLE")
                else:
                    require("review_ref" not in inputs, "INVALID_TRANSITION")
            if "verified_batch_ref" in flow and request["command_id"] == "qa.judge.evaluate":
                batch = self.artifacts.read_json(flow["verified_batch_ref"])
                entry = batch["cases"].get(inputs["test_id"])
                contract = self.artifacts.read_json(inputs["execution_contract_ref"])
                require(entry and contract["runtime"] == entry["observation_ref"]
                        and entry["run_id"] == inputs["run_id"], "BINDING_CHANGED")
            if "verified_batch_ref" in flow and request["command_id"] == "qa.outcome.combine":
                require(inputs["batch_ref"] == flow["verified_batch_ref"]
                        and inputs["rule_refs"] == flow.get("verified_rule_refs", [])
                        and inputs["judgment_refs"] == flow.get("verified_judgment_refs", []), "BINDING_CHANGED")
            if request["command_id"] == "qa.runtime.run":
                require(bool(inputs["cases"]) and len(inputs["cases"]) <= self._budget(campaign)["max_cases_per_plan"],
                        "BUDGET_EXHAUSTED", "Too many Runtime cases")
            if request["command_id"] in {"qa.repair.propose", "qa.repair.apply"}:
                self._check_repair_count(campaign, request["limits"])
            if command.get("approval"):
                self._matching_approval(db, flow, request["approval_refs"], "task",
                                        subject=binding_hash(request, for_approval=True))
            self._time(campaign)
            self._charge(campaign, "tasks")
            task = {"request": request, "slot": slot, "node": flow["node"], "status": "RUNNING", "result_ref": None,
                    "started": self._now(), "phase_revision": flow["revision"]}
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?)", (request["task_id"], workflow_id, slot, encoded(task)))
            self._save(db, flow, campaign, "TASK_REGISTERED")
            return self._task_view(task, created=True)

    @halt_on_rejected_work
    def advance(self, workflow_id, revision, event, *, facts=(), slot=None, identity_sha256=None):
        """Apply trusted internal observations; command outcomes go through finish_task."""
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            self._revision(flow, revision)
            campaign = self._campaign(db, flow["campaign"])
            system_events = {row[0] for row in self.defs.workflow["global_precedence"]}
            require(event not in {"ADMITTED", "RESUME_ADMITTED", "RESUME_VALIDATED", "REPORT_PUBLISHED"}
                    or event == "ADMITTED" and flow["node"] == "init", "INVALID_TRANSITION")
            draft_needed = (event == "DRAFT_NEEDED" and flow["node"] == "plan" and flow["active_task"] is None
                            and not any(key.startswith("plan_draft:") for key in flow["task_slots"]))
            if "command" in self.defs.nodes[flow["node"]]:
                require(event in system_events or draft_needed or event == "RETRY_CANDIDATE" and flow["node"] in RETRY_EVENTS,
                        "UNVERIFIED_OUTCOME")
            if draft_needed:
                facts = set(facts) | {"draft_not_already_reserved_for_binding"}
            return self._transition(db, flow, campaign, event, frozenset(facts), slot=slot, identity_sha256=identity_sha256)

    def publish_report(self, workflow_id, revision):
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            self._revision(flow, revision)
            require(flow["node"] == "report", "INVALID_TRANSITION")
            campaign = self._campaign(db, flow["campaign"])
            return self._publish_report(db, flow, campaign)

    def _publish_report(self, db, flow, campaign):
        snapshot = self._snapshot(db, flow)
        rows = db.execute("SELECT data FROM tasks WHERE workflow=? ORDER BY id", (flow["id"],))
        tasks = [self._task_view(strict_json(row[0])) for row in rows]
        rows = db.execute("SELECT data FROM attempts WHERE workflow=? ORDER BY id", (flow["id"],))
        attempts = [strict_json(row[0]) for row in rows]
        report = {"workflow": snapshot, "final_status": flow["disposition"], "tasks": tasks,
                  "attempts": attempts, "counters": campaign["counters"]}
        try:
            flow["report_ref"] = self._capture_json("workflow_report", report)
        except (OSError, ValueError):
            return self._transition(db, flow, campaign, "REPORT_PUBLICATION_FAILED", frozenset())
        return self._transition(db, flow, campaign, "REPORT_PUBLISHED", frozenset({"durable_result_projection"}))

    def resume(self, workflow_id, checkpoint, approval_ref):
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            if flow.get("resume_approval") == approval_ref:
                return self._snapshot(db, flow)
            require(self.state.check_history(db, flow, full=True) == checkpoint, "CHECKPOINT_CHANGED")
            self._matching_approval(db, flow, [approval_ref], "resume", checkpoint=checkpoint)
            campaign = self._campaign(db, flow["campaign"])
            if flow.get("stop_decision", {}).get("code") == "REQUEST_OUTCOME_UNCONFIRMED":
                require(not self._unresolved(db, campaign["id"]), "REQUEST_OUTCOME_UNCONFIRMED")
            flow["resume_approval"] = approval_ref
            self._transition(db, flow, campaign, "RESUME_ADMITTED", frozenset({"explicit_resume_with_checked_cap_and_blocker_change"}))
            return self._transition(db, flow, campaign, "RESUME_VALIDATED", frozenset())

    @halt_on_rejected_work
    def finish_task(self, workflow_id, revision, task_id, submission_id):
        """Consume untrusted host data through the installed deterministic verifier."""
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            task = self._task(db, task_id)
            request = task["request"]
            require(request["workflow_id"] == workflow_id, "BINDING_CHANGED")
            if task["result_ref"]:
                require(task["completed_submission"] == submission_id, "DUPLICATE_TASK")
                self.artifacts.verify_references(self.artifacts.read_json(task["result_ref"]))
                return self._snapshot(db, flow)
            self._revision(flow, revision)
            self._active(flow, task)
            verifier = self.verifiers.get(request["command_id"])
            require(verifier is not None, "CAPABILITY_UNAVAILABLE", "No trusted command verifier is configured")
            row = db.execute("SELECT data FROM submissions WHERE task=? AND submission=?",
                             (task_id, submission_id)).fetchone()
            require(row is not None, "RECORD_NOT_FOUND")
            submission = strict_json(row[0])
            self.artifacts.verify_references(request)
            self.artifacts.verify_references(submission)
            attempts = [self._verified_attempt(strict_json(raw)) for (raw,) in db.execute(
                "SELECT data FROM attempts WHERE task=? ORDER BY slot, number", (task_id,))]
            require(all(x.get("receipt") and x["receipt"]["request_state"] != "unknown"
                        and x["receipt"]["termination"] != "unconfirmed" for x in attempts), "REQUEST_OUTCOME_UNCONFIRMED")
            self.artifacts.verify_references(attempts)
            command = self.defs.command(request["command_id"], request["command_revision"])
            outcome = verifier(request, submission, tuple(attempts), self.artifacts)
            require(isinstance(outcome, VerifiedOutcome), "UNVERIFIED_OUTCOME")
            result = outcome.result | {"attempt_refs": [item["receipt_ref"] for item in attempts], "next_command_candidates": []}
            validate_result(result, request, command)
            require(result["revision"] == 1 and result["status"] not in {"READY", "RUNNING"}, "INVALID_TRANSITION")
            routes = self.defs.workflow["task_status_routes"][result["status"]]
            require(routes == "use_node_decision_event" or outcome.event in routes, "INVALID_TRANSITION")
            if command.get("execution") and result["status"] == "COMPLETED":
                no_call = outcome.event in {"NO_ELIGIBLE_REPAIR", "JUDGE_UNAVAILABLE_RECORDED"}
                processed = [a for a in attempts if a["receipt"]["request_state"] == "processed"]
                if command["execution"] == "runtime":
                    cases = set(request["inputs"]["cases"])
                    observed = {item["logical_slot"] for item in processed}
                    require(not observed & outcome.unrun_cases and observed | outcome.unrun_cases == cases,
                            "EVIDENCE_UNAVAILABLE", "Runtime batch does not account for every case")
                else:
                    require(no_call or processed, "EVIDENCE_UNAVAILABLE")
            self._verify_result_children(db, task, result)
            self.artifacts.verify_references(result)
            task["status"] = result["status"]
            task["completed_submission"] = submission_id
            db.execute("UPDATE tasks SET data=? WHERE id=?", (encoded(task), task_id))
            campaign = self._campaign(db, flow["campaign"])
            parent_id = request.get("parent_task_id")
            if parent_id:
                parent_command = self._task(db, parent_id)["request"]["command_id"]
                snapshot = self._save(db, flow, campaign, "CHILD_RESULT_RECORDED")
            else:
                parent_command = None
                event = outcome.event
                if event == "REGISTERED" and "verified_registration" in outcome.facts:
                    flow["registration_ref"] = result["outputs"]["registration_ref"]
                if event == "PLAN_FROZEN":
                    require(request["command_id"] == "qa.plan.freeze", "UNVERIFIED_OUTCOME")
                    frozen = self.artifacts.read_json(result["outputs"]["plan_ref"])
                    require(len(frozen["cases"]) <= self._budget(campaign)["max_cases_per_plan"], "BUDGET_EXHAUSTED")
                    event = {"evaluate_only": "PLAN_READY_EVIDENCE", "regression_only": "PLAN_READY_REGRESSION"}.get(
                        flow["mode"], "PLAN_READY_RUN")
                if event == "QA_CONFIRMED_FAIL" and outcome.required_failures is not None:
                    flow["required_failures"] = sorted(outcome.required_failures)
                    flow["failure_history"] = [json_sha256(flow["required_failures"])]
                if event == "REPAIR_ELIGIBLE" and "required_failures" in flow:
                    require(bool(flow["required_failures"]) and outcome.identity_sha256 == json_sha256(flow["required_failures"]),
                            "UNVERIFIED_OUTCOME")
                if event == "NEW_CANDIDATE" and "required_failures" in flow:
                    candidate = self.artifacts.read_json(result["outputs"]["candidate_ref"])
                    candidate_hash = candidate.get("manifest_sha256")
                    require(isinstance(candidate_hash, str) and DIGEST.fullmatch(candidate_hash), "EVIDENCE_UNAVAILABLE")
                    plan = self.artifacts.read_json(flow["plan_ref"])
                    seen = campaign["identities"].setdefault("candidate_manifests", [])
                    if candidate_hash == plan["source_sha256"] or candidate_hash in seen:
                        event = "DUPLICATE_CANDIDATE"
                        flow["stop_decision"] = {"code": event, "evidence_refs": result["evidence_refs"]}
                    else:
                        seen.append(candidate_hash)
                        flow["candidate_sha256"] = candidate_hash
                if event in {"REGRESSION_VERIFIED", "CONFIRMED_IMPROVEMENT_WITH_REMAINING_FAILURE"} and (
                    "required_failures" in flow or outcome.repair_assessment is not None
                ):
                    assessment = outcome.repair_assessment
                    require(isinstance(assessment, RepairAssessment) and task["node"] == "regression_full"
                            and assessment.candidate_sha256 == flow.get("candidate_sha256"), "UNVERIFIED_OUTCOME")
                    plan = self.artifacts.read_json(flow["plan_ref"])
                    require(assessment.verified_cases == {case["test_id"] for case in plan["cases"]}, "EVIDENCE_UNAVAILABLE")
                    if event == "REGRESSION_VERIFIED":
                        require(not assessment.required_failures and assessment.comparable and not assessment.new_blocker
                                and not assessment.quality_decline, "UNVERIFIED_OUTCOME")
                    else:
                        reason = repair_progress(frozenset(map(tuple, flow["required_failures"])),
                                                 flow["failure_history"], assessment)
                        if reason:
                            event = "NEW_REGRESSION_OR_NO_PROGRESS"
                            flow["stop_decision"] = {"code": reason, "evidence_refs": result["evidence_refs"]}
                        else:
                            require(bool(assessment.required_failures), "UNVERIFIED_OUTCOME")
                            flow["required_failures"] = sorted(assessment.required_failures)
                            flow["failure_history"].append(json_sha256(flow["required_failures"]))
                if "verified_runtime_batch" in outcome.facts:
                    flow["verified_batch_ref"] = result["outputs"]["batch_ref"]
                if "verified_rules" in outcome.facts:
                    flow.setdefault("verified_rule_refs", []).append(result["outputs"]["rules_ref"])
                if "verified_judgment" in outcome.facts:
                    flow.setdefault("verified_judgment_refs", []).append(result["outputs"]["judgment_ref"])
                if "verified_disagreement" in outcome.facts:
                    flow["judge_review_ref"] = result["outputs"]["evaluation_ref"]
                if "verdict" in result:
                    flow["qa_verdict"] = result["verdict"]
                expected_verdict = {"QA_PASS_HAS_CANDIDATE": "PASS", "QA_PASS_NO_CANDIDATE": "PASS",
                                    "QA_CONFIRMED_FAIL": "FAIL", "REGRESSION_VERIFIED": "PASS"}.get(outcome.event)
                require(expected_verdict is None or result.get("verdict") == expected_verdict, "UNVERIFIED_OUTCOME")
                if event.startswith("PLAN_READY_"):
                    flow["plan_ref"] = result["outputs"]["plan_ref"]
                if event == "NEW_CANDIDATE":
                    flow["candidate_ref"] = result["outputs"]["candidate_ref"]
                snapshot = self._transition(db, flow, campaign, event, outcome.facts,
                                            identity_sha256=outcome.identity_sha256)
            result["next_command_candidates"] = self.defs.command_candidates(snapshot["workflow"], parent_command=parent_command)
            result["evidence_refs"] = list({json_sha256(ref): ref for ref in (
                *result["evidence_refs"], *result["outputs"].values(), *result["attempt_refs"]
            )}.values())
            task["result_ref"] = self._capture_json("task_result", result)
            db.execute("UPDATE tasks SET data=? WHERE id=?", (encoded(task), task_id))
            return snapshot

    @halt_on_rejected_work
    def reserve_attempt(self, workflow_id, revision, task_id, attempt_id, logical_slot, *,
                        retry_approval=None, usage_upper_bound=None, prompt_sha256=None):
        """Return created=True only to the caller that may dispatch this attempt."""
        for value in (attempt_id, logical_slot):
            check_type(value, "id")
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            task = self._task(db, task_id)
            request = task["request"]
            require(request["workflow_id"] == workflow_id, "BINDING_CHANGED")
            command = self.defs.command(request["command_id"], request["command_revision"])
            kind = command.get("execution")
            require(kind in EXECUTIONS, "CAPABILITY_UNAVAILABLE")
            if kind == "judge":
                require(isinstance(prompt_sha256, str) and bool(DIGEST.fullmatch(prompt_sha256)), "PROMPT_BINDING_REQUIRED")
            else:
                require(prompt_sha256 is None, "INVALID_FIELDS")
            if kind == "runtime":
                require(logical_slot in request["inputs"]["cases"], "BINDING_CHANGED")
            else:
                require(logical_slot == request["inputs"].get("slot", "proposal"), "BINDING_CHANGED")
            slot = f"{task_id}:{logical_slot}"
            row = db.execute("SELECT data FROM attempts WHERE id=?", (attempt_id,)).fetchone()
            if row:
                previous = self._verified_attempt(strict_json(row[0]))
                require(previous["workflow"] == workflow_id and previous["slot"] == slot
                        and previous.get("prompt_sha256") == prompt_sha256, "BINDING_CHANGED")
                return {"attempt": previous, "created": False}
            self._revision(flow, revision)
            self._active(flow, task)
            campaign = self._campaign(db, flow["campaign"])
            require(not self._unresolved(db, campaign["id"]), "REQUEST_OUTCOME_UNCONFIRMED")
            self.artifacts.verify_references(request)
            rows = [self._verified_attempt(strict_json(data)) for (data,) in db.execute(
                "SELECT data FROM attempts WHERE campaign=?", (campaign["id"],))]
            parents = self._ancestors(db, task)
            self._admit_spending(campaign, rows, parents, kind, usage_upper_bound or {})
            previous = max((a for a in rows if a["slot"] == slot), key=lambda a: a["number"], default=None)
            if previous:
                previous = self._retryable(db, campaign["id"], slot)
                require(previous.get("prompt_sha256") == prompt_sha256, "BINDING_CHANGED")
                self._matching_approval(db, flow, [retry_approval] if retry_approval else [], "retry", previous=previous["id"])
                if flow.get("retry_grant") == {"slot": slot, "previous": previous["id"]}:
                    flow["retry_grant"] = None
                else:
                    require("parent_task_id" in request, "RETRY_NOT_AUTHORIZED", "Retry must go through recovery")
                    self._charge(campaign, "execution_retries")
            self._charge(campaign, EXECUTION_LIMIT[kind][4:])
            attempt = {"id": attempt_id, "campaign": campaign["id"], "workflow": workflow_id, "task": task_id,
                       "lineage": [item["request"]["task_id"] for item in parents], "slot": slot,
                       "logical_slot": logical_slot, "kind": kind,
                       "input_sha256": request["binding_sha256"], "started": self._now(),
                       "number": previous["number"] + 1 if previous else 1, "receipt": None,
                       "budget_at_start": {"counters": dict(campaign["counters"]), "limits": self._budget(campaign)}}
            if prompt_sha256 is not None:
                attempt["prompt_sha256"] = prompt_sha256
            self._safe(attempt)
            db.execute("INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (attempt_id, campaign["id"], workflow_id, task_id, slot, attempt["number"], encoded(attempt)))
            self._save(db, flow, campaign, "ATTEMPT_RESERVED")
            return {"attempt": attempt, "created": True}

    def settle_attempt(self, attempt_id, receipt):
        """Record a trusted collector's observation, including partial/unknown outcomes."""
        return self._record_attempt_receipt(attempt_id, receipt, recovery_ref=None)

    def reconcile_attempt(self, attempt_id, receipt, recovery_ref):
        """Recover a completed receipt through a trusted collector without a new start."""
        recovery = self.artifacts.read_json(recovery_ref)
        require_fields(recovery, ("attempt_id", "slot", "input_sha256", "number", "observed_receipt"))
        require(recovery["attempt_id"] == attempt_id and recovery["observed_receipt"] == receipt
                and receipt.get("request_state") == "processed"
                and receipt.get("termination") == "confirmed", "REQUEST_OUTCOME_UNCONFIRMED")
        return self._record_attempt_receipt(attempt_id, receipt, recovery_ref=recovery_ref)

    def _record_attempt_receipt(self, attempt_id, receipt, *, recovery_ref):
        require_fields(receipt, ("request_state", "termination", "code", "usage", "evidence_refs"),
                       ("retry_after_seconds", "prompt_observation_ref"))
        check_type(receipt["request_state"], ["processed", "not_started", "rejected", "unknown"])
        check_type(receipt["termination"], ["confirmed", "unconfirmed", "not_applicable"])
        check_type(receipt["code"], "id")
        check_type(receipt["evidence_refs"], "refs")
        validate_usage(receipt["usage"])
        require(receipt["evidence_refs"] or receipt["request_state"] == "unknown", "EVIDENCE_UNAVAILABLE")
        if "retry_after_seconds" in receipt:
            check_type(receipt["retry_after_seconds"], "nonnegative")
        if receipt["request_state"] == "processed":
            require(receipt["termination"] == "confirmed", "REQUEST_OUTCOME_UNCONFIRMED")
        self._safe(receipt)
        self.artifacts.verify_references(receipt)
        with self.state.transaction() as db:
            attempt = self._verified_attempt(self._read(db, "attempts", attempt_id))
            self._verify_prompt_observation(attempt, receipt)
            flow = self._flow(db, attempt["workflow"])
            previous = attempt["receipt"]
            if previous == receipt:
                return self._snapshot(db, flow)
            if recovery_ref is not None:
                recovered = self.artifacts.read_json(recovery_ref)
                require(all(recovered[k] == attempt[k] for k in ("slot", "input_sha256", "number")), "BINDING_CHANGED")
                require(not previous or previous["request_state"] == "unknown" or previous["termination"] == "unconfirmed",
                        "DUPLICATE_RECEIPT")
                attempt["recovery_ref"] = recovery_ref
                if previous:
                    attempt["prior_receipt_ref"] = attempt["receipt_ref"]
            else:
                require(not previous, "DUPLICATE_RECEIPT")
            attempt["receipt"] = receipt
            attempt["ended"] = max(attempt["started"], self._now())
            attempt["receipt_ref"] = self._capture_json("attempt_receipt", self._receipt_envelope(attempt))
            db.execute("UPDATE attempts SET data=? WHERE id=?", (encoded(attempt), attempt_id))
            if recovery_ref and flow.get("stop_decision", {}).get("attempt_id") == attempt_id:
                flow["stop_decision"]["recovered_receipt_ref"] = attempt["receipt_ref"]
            campaign = self._campaign(db, attempt["campaign"])
            settled = self._save(db, flow, campaign, "ATTEMPT_RECONCILED" if recovery_ref else "ATTEMPT_SETTLED")
            if flow["status"] != "RUNNING" or flow["node"] == "report":
                return settled
            decision = self._receipt_stop(db, campaign, attempt)
            if decision is None:
                return settled
            event, reason = decision
            flow["stop_decision"] = {
                "code": reason, "attempt_id": attempt["id"], "logical_slot": attempt["logical_slot"],
                "attempt_number": attempt["number"], "receipt_ref": attempt["receipt_ref"],
            }
            self._transition(db, flow, campaign, event, frozenset())
            return self._publish_report(db, flow, campaign)

    def _receipt_stop(self, db, campaign, attempt):
        receipt = attempt["receipt"]
        if receipt["request_state"] == "unknown" or receipt["termination"] == "unconfirmed":
            return "REQUEST_OUTCOME_UNCONFIRMED", "REQUEST_OUTCOME_UNCONFIRMED"
        if receipt["request_state"] not in {"not_started", "rejected"} or receipt["code"] not in TRANSIENT:
            return None
        try:
            self._retryable(db, campaign["id"], attempt["slot"], check_delay=False)
        except ContractError as error:
            if error.code == "REPEATED_FAILURE":
                return "REPEATED_TRANSPORT_ERROR", "REPEATED_FAILURE"
            if error.code == "BUDGET_EXHAUSTED":
                return "BUDGET_EXHAUSTED", "SLOT_ATTEMPT_LIMIT"
            raise
        budget = self._budget(campaign)
        counters = campaign["counters"]
        starts = EXECUTION_LIMIT[attempt["kind"]]
        if counters.get("execution_retries", 0) >= budget["max_execution_retries"]:
            return "BUDGET_EXHAUSTED", "CAMPAIGN_RETRY_LIMIT"
        if counters.get(starts[4:], 0) >= budget[starts]:
            return "BUDGET_EXHAUSTED", "CAMPAIGN_START_LIMIT"
        rows = [self._verified_attempt(strict_json(raw)) for (raw,) in db.execute(
            "SELECT data FROM attempts WHERE campaign=?", (campaign["id"],))]
        try:
            self._admit_spending(campaign, rows, [], attempt["kind"], {})
        except ContractError as error:
            if error.code in {"BUDGET_EXHAUSTED", "USAGE_NOT_OBSERVABLE", "CLOCK_UNCERTAIN"}:
                return HALT_EVENTS[error.code], error.code
            raise
        return None

    def approve_retry(self, workflow_id, attempt_id):
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            attempt = self._read(db, "attempts", attempt_id)
            require(attempt["workflow"] == workflow_id, "BINDING_CHANGED")
            latest = self._retryable(db, attempt["campaign"], attempt["slot"], check_delay=False)
            require(latest["id"] == attempt_id, "RETRY_NOT_AUTHORIZED")
            return self._approve(db, flow, {"workflow_id": workflow_id, "purpose": "retry", "previous": attempt_id})

    def _retryable(self, db, campaign, slot, *, check_delay=True):
        rows = [self._verified_attempt(strict_json(raw)) for (raw,) in db.execute(
            "SELECT data FROM attempts WHERE campaign=? AND slot=? ORDER BY number DESC", (campaign, slot))]
        require(bool(rows), "RETRY_NOT_AUTHORIZED")
        previous = rows[0]
        receipt = previous["receipt"]
        require(receipt and receipt["request_state"] != "unknown" and receipt["termination"] != "unconfirmed",
                "REQUEST_OUTCOME_UNCONFIRMED")
        require(receipt["request_state"] in {"not_started", "rejected"} and receipt["code"] in TRANSIENT,
                "RETRY_NOT_AUTHORIZED")
        policy = self.defs.policy["loops"]["execution_retry"]
        require(not any(item["receipt"] and (item["receipt"]["code"], item["receipt"]["request_state"])
                        == (receipt["code"], receipt["request_state"]) for item in rows[1:]), "REPEATED_FAILURE")
        require(len(rows) < policy["total_attempts_per_slot"], "BUDGET_EXHAUSTED")
        if check_delay:
            wait = max(policy["delays_seconds"][len(rows)-1], receipt.get("retry_after_seconds", 0))
            require(self._now() >= previous["ended"] + wait, "RETRY_NOT_DUE")
        self.artifacts.verify_references(receipt)
        return previous

    def _unresolved(self, db, campaign_id):
        for (raw,) in db.execute("SELECT data FROM attempts WHERE campaign=?", (campaign_id,)):
            receipt = self._verified_attempt(strict_json(raw))["receipt"]
            if not receipt or receipt["request_state"] == "unknown" or receipt["termination"] == "unconfirmed":
                return True
        return False

    @staticmethod
    def _receipt_envelope(attempt):
        fields = ("id", "campaign", "workflow", "task", "lineage", "slot", "logical_slot", "kind",
                  "input_sha256", "started", "number", "receipt", "ended")
        optional = ("budget_at_start", "recovery_ref", "prior_receipt_ref", "prompt_sha256")
        return {key: attempt[key] for key in (*fields, *optional) if key in attempt}

    def _verified_attempt(self, attempt):
        if attempt["kind"] == "judge":
            require(isinstance(attempt.get("prompt_sha256"), str) and bool(DIGEST.fullmatch(attempt["prompt_sha256"])),
                    "PROMPT_BINDING_REQUIRED")
        if attempt["receipt"]:
            require("receipt_ref" in attempt and self.artifacts.read_json(attempt["receipt_ref"])
                    == self._receipt_envelope(attempt), "EVIDENCE_CHANGED", "Attempt receipt no longer matches its slot")
            self._verify_prompt_observation(attempt, attempt["receipt"])
            if "recovery_ref" in attempt:
                recovered = self.artifacts.read_json(attempt["recovery_ref"])
                require(recovered["attempt_id"] == attempt["id"] and recovered["observed_receipt"] == attempt["receipt"]
                        and all(recovered[key] == attempt[key] for key in ("slot", "input_sha256", "number")),
                        "EVIDENCE_CHANGED")
            if "prior_receipt_ref" in attempt:
                prior = self.artifacts.read_json(attempt["prior_receipt_ref"])
                require(all(prior[key] == attempt[key] for key in ("id", "slot", "input_sha256", "number"))
                        and (prior["receipt"]["request_state"] == "unknown" or prior["receipt"]["termination"] == "unconfirmed"),
                        "EVIDENCE_CHANGED")
        return attempt

    def _verify_prompt_observation(self, attempt, receipt):
        observation = receipt.get("prompt_observation_ref")
        if attempt["kind"] != "judge":
            require(observation is None, "INVALID_FIELDS")
            return
        if observation is None:
            require(receipt["request_state"] != "processed", "PROMPT_OBSERVATION_REQUIRED")
            return
        require(observation in receipt["evidence_refs"] and observation["kind"] == "judge_prompt_observation",
                "PROMPT_OBSERVATION_REQUIRED")
        proof = self.artifacts.read_json(observation)
        require_fields(proof, ("attempt_id", "task_id", "slot", "input_sha256", "session_id", "telemetry_ref",
                               "stdout_ref"))
        require((proof["attempt_id"], proof["task_id"], proof["slot"], proof["input_sha256"])
                == (attempt["id"], attempt["task"], attempt["slot"], attempt["input_sha256"]), "BINDING_CHANGED")
        check_type(proof["session_id"], "id")
        check_type(proof["telemetry_ref"], "ref")
        check_type(proof["stdout_ref"], "ref")
        require(proof["telemetry_ref"]["kind"] == "judge_telemetry" and proof["stdout_ref"]["kind"] == "judge_trace"
                and all(proof[key] in receipt["evidence_refs"] for key in ("telemetry_ref", "stdout_ref")),
                "PROMPT_OBSERVATION_REQUIRED")
        events = [strict_json(line) for line in self.artifacts.read(proof["stdout_ref"]).splitlines() if line.strip()]
        require(all(isinstance(event, dict) for event in events), "INVALID_FIELDS")
        sessions = [event.get("thread_id") for event in events if event.get("type") == "thread.started"]
        require(sessions == [proof["session_id"]], "BINDING_CHANGED")
        telemetry = self.artifacts.read_json(proof["telemetry_ref"])
        require(isinstance(telemetry, list) and all(isinstance(row, dict) for row in telemetry), "INVALID_FIELDS")
        hashes = [row.get("prompt_sha256") for row in telemetry if row.get("name") == "codex.user_prompt"]
        require(hashes == [attempt["prompt_sha256"]], "PROMPT_BINDING_CHANGED")
        if receipt["request_state"] == "processed":
            kinds = [event.get("type") for event in events]
            require(kinds[0] == "thread.started" and kinds.count("turn.started") == 1
                    and kinds.count("turn.completed") == 1 and kinds[-1] == "turn.completed"
                    and not {"turn.failed", "error"} & set(kinds), "REQUEST_OUTCOME_UNCONFIRMED")

    def _ancestors(self, db, task):
        parents = [task]
        while ident := parents[-1]["request"].get("parent_task_id"):
            parent = self._task(db, ident)
            require(parent["request"]["workflow_id"] == task["request"]["workflow_id"]
                    and all(item["request"]["task_id"] != ident for item in parents), "BINDING_CHANGED")
            parents.append(parent)
        return parents

    def _admit_spending(self, campaign, attempts, parents, kind, upper):
        budget = self._budget(campaign)
        self._time(campaign)
        self._spend_check(attempts, budget, upper)
        for parent in parents:
            request = parent["request"]
            limits = request["limits"]
            self._time(campaign, limits, parent["started"])
            rows = [a for a in attempts if request["task_id"] in a["lineage"]]
            counter = EXECUTION_LIMIT[kind]
            if counter in limits:
                require(sum(a["kind"] == kind for a in rows) < limits[counter], "BUDGET_EXHAUSTED")
            if kind == "repair_proposal":
                self._check_repair_count(campaign, limits)
            self._spend_check(rows, limits, upper)

    @staticmethod
    def _check_repair_count(campaign, limits):
        if "max_repair_iterations" in limits:
            require(0 < campaign["counters"].get("repair_cycles", 0) <= limits["max_repair_iterations"], "BUDGET_EXHAUSTED")

    @staticmethod
    def _spend_check(rows, limits, upper):
        for field in ("tokens", "cost_microusd"):
            bound = limits.get("max_" + field)
            if bound is None:
                continue
            observed = [row["receipt"]["usage"][field] for row in rows
                        if row["receipt"] and row["receipt"]["request_state"] != "not_started"]
            require(all(type(value) is int for value in observed), "USAGE_NOT_OBSERVABLE")
            remaining = bound - sum(observed)
            require(remaining > 0, "BUDGET_EXHAUSTED")
            if limits.get("spending_mode", "observed") == "strict":
                cap = upper.get(field)
                require(type(cap) is int and 0 <= cap <= remaining, "BUDGET_EXHAUSTED", "Trustworthy upper bound required")

    def _verify_result_children(self, db, task, result):
        ident = task["request"]["task_id"]
        rows = db.execute("SELECT data FROM tasks WHERE workflow=?", (task["request"]["workflow_id"],))
        children = [child for (raw,) in rows if (child := strict_json(raw))["request"].get("parent_task_id") == ident]
        require(set(result["child_task_ids"]) == {child["request"]["task_id"] for child in children}, "BINDING_CHANGED")
        if result["status"] == "COMPLETED":
            require(all(child["result_ref"] for child in children), "DEPENDENCY_BLOCKED")
            for child in children:
                self.artifacts.read(child["result_ref"])

    def _transition(self, db, flow, campaign, event, facts, *, slot=None, identity_sha256=None):
        w = self.defs.workflow
        node = flow["node"]
        dst, disposition = self.defs.edge(node, event)
        constraints = w["event_constraints"].get(event, {})
        require("entry_modes" not in constraints or flow["mode"] in constraints["entry_modes"], "PRECONDITION_FAILED")
        require("recovery_origin" not in constraints or flow["origin"] == constraints["recovery_origin"], "PRECONDITION_FAILED")
        require("review_return" not in constraints or flow["review_return"] == constraints["review_return"], "PRECONDITION_FAILED")
        require("required_fact" not in constraints or constraints["required_fact"] in facts, "PRECONDITION_FAILED")
        if event == "RESTORED":
            require(not self._unresolved(db, campaign["id"]), "REQUEST_OUTCOME_UNCONFIRMED")
        if event in {"REUSED_RUNTIME_RESULT", "REUSED_JUDGE_RESULT", "REUSED_PROPOSAL_RESULT"}:
            paused_task = flow.get("paused_task")
            require(paused_task is not None, "EVIDENCE_UNAVAILABLE")
            task = self._task(db, paused_task)
            require(task["status"] == "COMPLETED" and task["result_ref"], "EVIDENCE_UNAVAILABLE")
            result = self.artifacts.read_json(task["result_ref"])
            require(result["binding_sha256"] == task["request"]["binding_sha256"], "BINDING_CHANGED")
            self.artifacts.verify_references(result)
        if event == "RETRY_CANDIDATE" or event in RETRY_EVENTS.values():
            require(slot is not None, "PRECONDITION_FAILED")
            previous = self._retryable(db, campaign["id"], slot)
            expected_task = flow["active_task"] if event == "RETRY_CANDIDATE" else flow.get("paused_task")
            require(previous["task"] == expected_task and previous["workflow"] == flow["id"], "BINDING_CHANGED")
            if event != "RETRY_CANDIDATE":
                approvals = db.execute("SELECT data FROM approvals WHERE workflow=?", (flow["id"],))
                require(any((body := strict_json(raw)).get("purpose") == "retry" and body.get("previous") == previous["id"]
                            for (raw,) in approvals), "RETRY_NOT_AUTHORIZED")
                flow["retry_grant"] = {"slot": slot, "previous": previous["id"]}
        if dst not in {"report", *w["terminal"], "$disposition"}:
            self._time(campaign)
        if counter := self.defs.charge(node, event):
            if counter in {"repair_cycles", "regression_cycles", "judge_resolutions"}:
                require(isinstance(identity_sha256, str) and bool(DIGEST.fullmatch(identity_sha256)), "PRECONDITION_FAILED")
                seen = campaign["identities"].setdefault(counter, [])
                require(identity_sha256 not in seen, "REPEATED_FAILURE" if counter == "repair_cycles" else "DUPLICATE_CYCLE")
                seen.append(identity_sha256)
            self._charge(campaign, counter)
        if event in w["bindings_on_edges"]:
            bindings = w["bindings_on_edges"][event]
            if "set_recovery_origin" in bindings:
                origin = bindings["set_recovery_origin"]
                flow["origin"] = node if origin == "source_node" else origin
            if "set_review_return" in bindings:
                flow["review_return"] = node
        if dst == "report":
            flow["disposition"] = disposition
            if node in w["dynamic_targets"]["$cursor"]:
                flow["cursor"] = "plan" if event == "DRAFT_RECORDED" else node
        elif dst == "$cursor":
            dst = flow["cursor"]
            require(dst in w["dynamic_targets"]["$cursor"], "CHECKPOINT_CHANGED")
        elif dst == "$disposition":
            dst = w["dynamic_targets"]["$disposition"][flow["disposition"]]
        if event == "NEW_CANDIDATE":
            flow["candidate_status"] = "STAGED"
        elif event == "REGRESSION_VERIFIED":
            flow["candidate_status"] = "VERIFIED"
        elif event in {"DUPLICATE_CANDIDATE", "REGRESSION_HELD", "PRIORITY_GATE_HELD", "NEW_REGRESSION_OR_NO_PROGRESS"}:
            flow["candidate_status"] = "HELD"
        if event == "REPORT_PUBLISHED" and flow["candidate_status"] == "VERIFIED":
            flow["candidate_status"] = "PENDING_APPROVAL"
        if flow["active_task"] and (dst == "recover" or dst == "report" and disposition in {"BLOCKED", "INTERRUPTED", "WAITING"}):
            active = self._task(db, flow["active_task"])
            if active["status"] == "RUNNING":
                flow["paused_task"] = flow["active_task"]
        flow["active_task"] = (flow.pop("paused_task", None) if event == "RESTORED" or event in RETRY_EVENTS.values()
                               else None)
        flow["node"] = dst
        flow["status"] = dst.upper() if dst in w["terminal"] + w["suspended"] else "RUNNING"
        return self._save(db, flow, campaign, event)

    def _approve(self, db, flow, body):
        ref = self._capture_json("operator_approval", body)
        db.execute("INSERT OR IGNORE INTO approvals VALUES (?, ?, ?)", (ref["sha256"], flow["id"], encoded(body)))
        return ref

    def _matching_approval(self, db, flow, refs, purpose, **bound):
        for ref in refs:
            body = self.artifacts.read_json(ref)
            row = db.execute("SELECT data FROM approvals WHERE digest=? AND workflow=?",
                             (ref["sha256"], flow["id"])).fetchone()
            if row and body == strict_json(row[0]) and body.get("purpose") == purpose and all(
                body.get(key) == value for key, value in bound.items()
            ):
                return body
        require(False, "APPROVAL_REQUIRED")

    def _save(self, db, flow, campaign, event):
        self._safe(flow)
        campaign["last_clock"] = max(campaign["last_clock"], self._elapsed_clock())
        db.execute("UPDATE campaigns SET data=? WHERE id=?", (encoded(campaign), campaign["id"]))
        checkpoint = self.state.checkpoint(db, flow, event, campaign["counters"])
        return {"workflow": flow, "checkpoint": checkpoint}

    def _halt_current(self, workflow_id, revision, event, *, reason):
        with self.state.transaction() as db:
            flow = self._flow(db, workflow_id)
            if flow["revision"] != revision or flow["status"] != "RUNNING" or flow["node"] == "report":
                return
            campaign = self._campaign(db, flow["campaign"])
            flow["stop_decision"] = {"code": reason}
            halted = self._transition(db, flow, campaign, event, frozenset())
        try:
            self.publish_report(workflow_id, halted["workflow"]["revision"])
        except ContractError as error:
            if error.code != "CHECKPOINT_CHANGED":
                raise

    def _snapshot(self, db, flow):
        return {"workflow": flow, "checkpoint": self.state.check_history(db, flow)}

    def _now(self):
        return int(self.clock())

    def _elapsed_clock(self):
        now = self._now()
        if self._clock_anchor:
            wall, monotonic = self._clock_anchor
            return max(now, int(wall + time.monotonic() - monotonic))
        return now

    def _time(self, campaign, limits=None, started=None):
        now = self._elapsed_clock()
        policy = self._budget(campaign)
        require(now >= campaign["last_clock"], "CLOCK_UNCERTAIN")
        campaign["last_clock"] = now
        require(now - campaign["created"] < policy["max_elapsed_seconds"] - policy["cleanup_reserve_seconds"],
                "BUDGET_EXHAUSTED", "Campaign deadline reached")
        if limits and "max_elapsed_seconds" in limits:
            require(now - started < limits["max_elapsed_seconds"], "BUDGET_EXHAUSTED", "Task deadline reached")

    def _charge(self, campaign, counter, limit=None):
        if limit is None:
            limit = self._budget(campaign)["max_" + counter]
        counts = campaign["counters"]
        used = counts.get(counter, 0)
        require(used < limit, "BUDGET_EXHAUSTED", f"{counter} limit reached")
        counts[counter] = used + 1

    def _budget(self, campaign):
        return self.defs.policy["budget"] | campaign["caps"]

    def _campaign(self, db, ident):
        data = self._read(db, "campaigns", ident)
        require(data["definitions"] == self.defs.digest, "BINDING_CHANGED", "Registry or policy changed")
        return data

    def _flow(self, db, ident):
        data = self._read(db, "workflows", ident)
        self.state.check_history(db, data)
        return data

    def _task(self, db, ident):
        return self._read(db, "tasks", ident)

    @staticmethod
    def _read(db, table, ident):
        row = db.execute(f"SELECT data FROM {table} WHERE id=?", (ident,)).fetchone()
        require(row is not None, "RECORD_NOT_FOUND")
        return strict_json(row[0])

    @staticmethod
    def _revision(flow, revision):
        require(type(revision) is int and flow["revision"] == revision, "CHECKPOINT_CHANGED")

    @staticmethod
    def _active(flow, task):
        ident = task["request"].get("parent_task_id", task["request"]["task_id"])
        require(task["request"].get("workflow_id") == flow["id"] and task["status"] == "RUNNING"
                and flow["active_task"] == ident and task["node"] == flow["node"], "INVALID_TRANSITION")

    @staticmethod
    def _task_view(task, *, created=False):
        return {"task_id": task["request"]["task_id"], "status": task["status"], "result_ref": task["result_ref"], "created": created}

    def _safe(self, data):
        self.artifacts.assert_safe(encoded(data).encode("utf-8"))

    def _capture_json(self, kind, data):
        raw = encoded(data).encode("utf-8")
        self.artifacts.assert_safe(raw)
        return self.artifacts.capture(kind, raw)
