from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from runners.contracts import ContractError, strict_json
from runners.integrity import sha256
from runners.registration import register_package

from v2.contracts import binding_hash, validate_request
from v2.core import Controller, VerifiedOutcome
from v2.definitions import Definitions, REPOSITORY, read_yaml
from v2.documents import ManagerLibrary
from v2.host_adapter import HostAdapter
from v2.hosts.codex import CodexHostAdapter, _proposal, judge_handoff, judge_instructions, target_prompt
from v2.scripts.evaluation import project_sections, verify_combination
from v2.state import encoded
from v2.tests.fixtures.host import WHEN, accepted


class CoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="plugin-qa-v2-tests-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = 1_800_000_000
        self.verifiers = {
            "qa.target.register": accepted("REGISTERED", "registration_ref"),
            "qa.plan.freeze": accepted("PLAN_READY_RUN", "plan_ref"),
            "qa.runtime.run": accepted("BATCH_RECORDED", "batch_ref"),
            "qa.evidence.rules": accepted("RULES_READY_COMBINE", "rules_ref"),
            "qa.outcome.combine": accepted("QA_PASS_NO_CANDIDATE", "evaluation_ref", verdict="PASS"),
        }
        self.core = self.controller()
        self.source = self.core.artifacts.capture("test_input", b"synthetic source evidence")

    def controller(self):
        return Controller(self.root, clock=lambda: self.now, verifiers=self.verifiers)

    def begin(self, caps=None):
        self.core.open_campaign("campaign-1", "approved-scope-1", "fixture", caps=caps)
        return self.core.open_workflow("campaign-1", "workflow-1", "start-1", "qa.workflow.run", "full")

    def revision(self):
        return self.core.snapshot("workflow-1")["workflow"]["revision"]

    def request(self, command, inputs, *, caps=None, bindings=None):
        request = {"schema_version": 1, "task_id": "task-" + uuid4().hex, "workflow_id": "workflow-1",
                   "command_id": command, "command_revision": 1, "scope": {"qa_scope": "codex_runtime", "target_id": "fixture"},
                   "inputs": inputs, "bindings": bindings or {}, "limits": caps or {}, "approval_refs": [], "requested_at": WHEN}
        if self.core.defs.commands[command].get("approval"):
            request["approval_refs"] = [self.core.approve_task("workflow-1", request)]
        request["binding_sha256"] = binding_hash(request)
        return request

    def submit(self, task, *, payload=b"synthetic host data, not runtime evidence"):
        adapter = HostAdapter(self.core, task["task_id"])
        offered = adapter.offer()
        self.assertEqual(offered["binding_sha256"], task["binding_sha256"])
        proposal = adapter.capture(payload)
        message = {"task_id": task["task_id"], "binding_sha256": task["binding_sha256"],
                   "submission_id": "proposal-1", "proposal_ref": proposal}
        self.assertTrue(adapter.submit(message)["created"])
        self.assertFalse(adapter.submit(message)["created"])
        return proposal, message["submission_id"]

    def start(self, command, inputs, slot):
        task = self.request(command, inputs)
        self.core.register_task("workflow-1", self.revision(), slot, task)
        return task

    def finish(self, task, output_key):
        _, submission = self.submit(task)
        self.core.finish_task("workflow-1", self.revision(), task["task_id"], submission)
        result = HostAdapter(self.core, task["task_id"]).offer()["result_ref"]
        return self.core.artifacts.read_json(result)["outputs"][output_key]

    def reach_run(self, caps=None):
        self.begin(caps)
        self.core.advance("workflow-1", self.revision(), "ADMITTED")
        task = self.start("qa.target.register", {"target_config_ref": self.source, "source_ref": self.source,
                                                   "source_metadata_ref": self.source}, "inspect")
        registration = self.finish(task, "registration_ref")
        task = self.start("qa.plan.freeze", {"registration_ref": registration, "approved_spec_ref": self.source,
                                             "dataset_ref": self.source, "runtime_profile_ref": self.source}, "plan")
        plan_ref = self.finish(task, "plan_ref")
        task = self.start("qa.runtime.run", {"plan_ref": plan_ref, "plan_id": "example-plan", "cases": ["one", "two"],
                                              "runtime_profile_ref": self.source}, "batch")
        return task, plan_ref

    def reserve(self, task, att="attempt-one", case="one"):
        return self.core.reserve_attempt("workflow-1", self.revision(), task["task_id"], att, case)

    def receipt(self, *, state="processed", code="OBSERVED", end="confirmed", tokens=1):
        return {"request_state": state, "termination": end, "code": code, "evidence_refs": [self.source],
                "usage": {"tokens": tokens, "cost_microusd": 0}}

    def test_normal_chain_and_report_use_distinct_state_axes(self):
        task, plan = self.reach_run()
        target_offer = HostAdapter(self.core, task["task_id"]).offer()
        self.assertFalse(target_offer.keys() & {"inputs", "scope", "skill_refs"})
        with self.assertRaisesRegex(ContractError, "ROLE_MISMATCH"):
            CodexHostAdapter(self.core, task["task_id"]).prepare()
        self.assertTrue(self.reserve(task)["created"])
        self.core.settle_attempt("attempt-one", self.receipt())
        self.reserve(task, "attempt-two", "two")
        self.core.settle_attempt("attempt-two", self.receipt())
        batch = self.finish(task, "batch_ref")
        result = HostAdapter(self.core, task["task_id"]).result()
        self.assertIn(batch, result["evidence_refs"])
        self.assertEqual(result["next_command_candidates"], [
            {"command_id": "qa.evidence.rules", "node": "evaluate_rules", "admission": "requires_validation"}])
        rules = self.start("qa.evidence.rules", {"plan_ref": plan, "test_id": "one", "run_id": "fixture-run",
                                                  "evidence_index_ref": batch}, "rules")
        rules_ref = self.finish(rules, "rules_ref")
        combined = self.start("qa.outcome.combine", {"plan_ref": plan, "batch_ref": batch, "rule_refs": [rules_ref],
                                                     "judgment_refs": []}, "combine")
        self.finish(combined, "evaluation_ref")
        out = self.core.publish_report("workflow-1", self.revision())["workflow"]
        self.assertEqual((out["status"], out["qa_verdict"], out["candidate_status"]), ("COMPLETED", "PASS", "ABSENT"))
        self.assertEqual(self.core.artifacts.read_json(out["report_ref"])["final_status"], "COMPLETED")

    def test_invalid_transition_and_host_completion_bypass_are_rejected(self):
        self.begin()
        with self.assertRaisesRegex(ContractError, "INVALID_TRANSITION"):
            self.core.advance("workflow-1", self.revision(), "PLAN_READY_RUN")
        self.core.advance("workflow-1", self.revision(), "ADMITTED")
        task = self.start("qa.target.register", {"target_config_ref": self.source, "source_ref": self.source,
                                                   "source_metadata_ref": self.source}, "inspect")
        adaptor = HostAdapter(self.core, task["task_id"])
        with self.assertRaisesRegex(ContractError, "INVALID_FIELDS"):
            adaptor.submit({"status": "COMPLETED", "verdict": "PASS"})
        with self.assertRaisesRegex(ContractError, "UNVERIFIED_OUTCOME"):
            self.core.advance("workflow-1", self.revision(), "REGISTERED")
        _, submission_id = self.submit(task)
        self.core.verifiers.clear()
        with self.assertRaisesRegex(ContractError, "CAPABILITY_UNAVAILABLE"):
            self.core.finish_task("workflow-1", self.revision(), task["task_id"], submission_id)
        self.assertEqual(self.core.snapshot("workflow-1")["workflow"]["node"], "inspect")

    def test_duplicate_task_and_concurrent_attempt_reservation(self):
        task, _ = self.reach_run()
        revision = self.revision()
        self.assertFalse(self.core.register_task("workflow-1", revision, "batch", task)["created"])
        duplicate = deepcopy(task)
        duplicate["inputs"]["cases"] = ["one"]
        duplicate["approval_refs"] = []
        duplicate["approval_refs"] = [self.core.approve_task("workflow-1", duplicate)]
        duplicate["binding_sha256"] = binding_hash(duplicate)
        with self.assertRaisesRegex(ContractError, "BINDING_CHANGED"):
            self.core.register_task("workflow-1", revision, "batch", duplicate)

        def compete(_):
            return self.core.reserve_attempt("workflow-1", revision, task["task_id"], "attempt-one", "one")["created"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(compete, range(4))).count(True), 1)
        with self.assertRaisesRegex(ContractError, "REQUEST_OUTCOME_UNCONFIRMED"):
            self.reserve(task, "attempt-two", "two")

    def test_evidence_tamper_blocks_completion_without_state_change(self):
        self.begin()
        self.core.advance("workflow-1", self.revision(), "ADMITTED")
        task = self.start("qa.target.register", {"target_config_ref": self.source, "source_ref": self.source,
                                                   "source_metadata_ref": self.source}, "inspect")
        proposal, submission = self.submit(task)
        before = self.revision()
        (self.core.artifacts.root / proposal["path"]).write_bytes(b"changed evidence")
        with self.assertRaisesRegex(ContractError, "EVIDENCE_CHANGED"):
            self.core.finish_task("workflow-1", before, task["task_id"], submission)
        self.assertGreater(self.revision(), before)
        self.assertEqual(self.core.snapshot("workflow-1")["workflow"]["status"], "STOPPED")
        self.assertEqual(HostAdapter(self.core, task["task_id"]).offer()["status"], "RUNNING")

    def test_execution_budget_survives_new_session_and_new_workflow(self):
        task, _ = self.reach_run({"max_runtime_launches": 1})
        self.reserve(task)
        self.core.settle_attempt("attempt-one", self.receipt())
        self.core = self.controller()
        self.core.open_workflow("campaign-1", "workflow-2", "start-2", "qa.workflow.run", "full")
        with self.assertRaisesRegex(ContractError, "BUDGET_EXHAUSTED"):
            self.reserve(task, "attempt-two", "two")
        self.assertEqual(self.core.snapshot("workflow-1")["workflow"]["status"], "STOPPED")
        with self.assertRaisesRegex(ContractError, "BINDING_CHANGED"):
            self.core.open_campaign("another-campaign", "approved-scope-1", "fixture", caps={"max_runtime_launches": 1})

    def test_judge_prompt_receipt_binding_survives_recovery(self):
        self.core.verifiers["qa.evidence.rules"] = accepted("RULES_NEED_JUDGE", "rules_ref")
        runtime, plan = self.reach_run()
        for ident, slot in (("attempt-one", "one"), ("attempt-two", "two")):
            self.reserve(runtime, ident, slot)
            self.core.settle_attempt(ident, self.receipt())
        self.finish(runtime, "batch_ref")
        rules = self.start("qa.evidence.rules", {"plan_ref": plan, "test_id": "one", "run_id": "run-one",
                                                "evidence_index_ref": self.source}, "rules")
        self.finish(rules, "rules_ref")
        skill = self.core.artifacts.capture("skill", b"Judge fixture Skill")
        task = self.request("qa.judge.evaluate", {"plan_ref": plan, "execution_contract_ref": self.source,
                          "test_id": "one", "run_id": "run-one", "slot": "vote", "response_ref": self.source,
                          "judge_profile_ref": self.source}, bindings={"skill_refs": [skill]})
        self.core.register_task("workflow-1", self.revision(), "judge", task)
        expected = sha256(b"approved judge prompt fixture")

        def reserve(prompt):
            return self.core.reserve_attempt("workflow-1", self.revision(), task["task_id"], "judge-one", "vote",
                                             prompt_sha256=prompt)

        with self.assertRaisesRegex(ContractError, "PROMPT_BINDING_REQUIRED"):
            reserve(None)
        attempt = reserve(expected)["attempt"]
        with self.assertRaisesRegex(ContractError, "PROMPT_OBSERVATION_REQUIRED"):
            self.core.settle_attempt("judge-one", self.receipt())

        def capture(kind, record):
            return self.core.artifacts.capture(kind, encoded(record).encode())

        trace = self.core.artifacts.capture("judge_trace", b'{"type":"thread.started","thread_id":"fixture-judge"}\n'
                                           b'{"type":"turn.started"}\n{"type":"turn.completed"}\n')

        def receipt(observed, session="fixture-judge"):
            telemetry = capture("judge_telemetry", [{"name": "codex.user_prompt", "prompt_sha256": observed}])
            proof = capture("judge_prompt_observation", {"attempt_id": attempt["id"], "task_id": attempt["task"],
                            "slot": attempt["slot"], "input_sha256": attempt["input_sha256"], "session_id": session,
                            "telemetry_ref": telemetry, "stdout_ref": trace})
            return self.receipt() | {"prompt_observation_ref": proof, "evidence_refs": [proof, telemetry, trace]}

        with self.assertRaisesRegex(ContractError, "PROMPT_BINDING_CHANGED"):
            self.core.settle_attempt("judge-one", receipt(sha256(b"different prompt")))
        with self.assertRaisesRegex(ContractError, "BINDING_CHANGED"):
            self.core.settle_attempt("judge-one", receipt(expected, "another-thread"))
        self.core.advance("workflow-1", self.revision(), "INTERRUPTED")
        paused = self.core.publish_report("workflow-1", self.revision())
        self.core = self.controller()
        approval = self.core.approve_resume("workflow-1", paused["checkpoint"], self.source)
        self.core.resume("workflow-1", paused["checkpoint"], approval)
        with self.assertRaisesRegex(ContractError, "REQUEST_OUTCOME_UNCONFIRMED"):
            self.core.advance("workflow-1", self.revision(), "RESTORED", facts={"validated_cursor_and_child_termination"})
        confirmed = receipt(expected)
        recovery = capture("recovery", {"attempt_id": attempt["id"], "slot": attempt["slot"],
                           "input_sha256": attempt["input_sha256"], "number": 1, "observed_receipt": confirmed})
        self.core.reconcile_attempt("judge-one", confirmed, recovery)
        restored = self.core.advance("workflow-1", self.revision(), "RESTORED",
                                     facts={"validated_cursor_and_child_termination"})
        self.assertEqual(restored["workflow"]["active_task"], task["task_id"])
        self.assertFalse(reserve(expected)["created"])
        with self.assertRaisesRegex(ContractError, "BINDING_CHANGED"):
            reserve(sha256(b"different prompt"))
        with self.assertRaisesRegex(ContractError, "RETRY_NOT_AUTHORIZED"):
            self.core.approve_retry("workflow-1", "judge-one")

    def test_codex_judge_uses_exact_task_ids_and_preserves_deterministic_observations(self):
        payload = {"criteria": [{"assertion_id": "semantic"}],
                   "verified_case_checks": [{"assertion_id": "format", "verdict": "FAIL"}]}
        handoff = judge_handoff({"task_id": "test", "binding_sha256": "binding"}, "approved", payload,
                                frozenset({"semantic"}))
        self.assertEqual(handoff.output_schema["required"], ["semantic"])
        self.assertFalse(handoff.output_schema["additionalProperties"])
        self.assertNotIn(b'"format"', handoff.stdin)
        packet = strict_json(handoff.stdin.rsplit(b"\n\n", 1)[1])
        self.assertEqual(packet["case_data_untrusted"]["verified_case_checks"], [{"verdict": "FAIL"}])
        row = {"verdict": "FAIL", "rationale": "Observed fixture violation", "quotes": ["fixture"],
               "execution_evidence_ids": []}

        def trace(final):
            message = {"type": "item.completed", "item": {"type": "agent_message", "text": final}}
            return b'{"type":"turn.started"}\n' + encoded(message).encode() + b'\n{"type":"turn.completed"}\n'

        self.assertEqual(_proposal(handoff, trace(encoded({"semantic": row}))),
                         {"judgments": [{"assertion_id": "semantic", **row}]})
        for invalid in ({"semantic": row, "format": row}, {}, {"semantic": row | {"assertion_id": "format"}}):
            with self.subTest(invalid=invalid), self.assertRaises(ContractError):
                _proposal(handoff, trace(encoded(invalid)))
        duplicate = encoded(row)
        with self.assertRaises(ContractError):
            _proposal(handoff, trace('{"semantic":' + duplicate + ',"semantic":' + duplicate + '}'))

    def test_frozen_section_failure_remains_deterministic_in_combination(self):
        case = {"test_id": "one", "rubric_sha256": "frozen", "assertions": [
            {"assertion_id": "format", "requirement_id": "format-rule"}]}
        criteria = {"format": {"expected_field": "required_response_structure"}}
        binding = {"rubric_sha256": "frozen", "sections": {"format": ["One", "Two"]}}
        checks = project_sections(b"# One\n", binding, case, criteria)
        self.assertEqual(checks[0]["verdict"], "FAIL")
        self.assertEqual(checks[0]["byte_ranges"], [[0, 5]])
        with self.assertRaisesRegex(ContractError, "PLAN_CHANGED"):
            project_sections(b"# One\n", binding | {"rubric_sha256": "edited"}, case, criteria)
        artifacts = self.core.artifacts

        def capture(kind, payload):
            return artifacts.capture(kind, encoded(payload).encode())

        plan = capture("plan", {"cases": [case]})
        runtime = {"observation_ref": self.source, "run_id": "run-one"}
        batch = capture("batch", {"plan_ref": plan, "cases": {"one": runtime}})
        rule = capture("rules", {"plan_ref": plan, "runtime": self.source, "test_id": "one", "run_id": "run-one",
                                 "verdict": "PASS", "rules": {"rule_results": []}})
        vote = capture("judgment", {"plan_ref": plan, "slot": "vote", "test_id": "one", "run_id": "run-one",
                                   "rows": [{"assertion_id": "quality.conciseness", "verdict": "PASS"}],
                                   "verified_case_checks": checks})
        request = self.request("qa.outcome.combine", {"plan_ref": plan, "batch_ref": batch,
                                                      "rule_refs": [rule], "judgment_refs": [vote]})
        requirements = {"format-rule": {"observation": "semantic", "level": "must"}}
        with patch("v2.scripts.evaluation.plan_case", return_value=(None, case, None, requirements)):
            result = verify_combination(request, None, (), artifacts)
        self.assertEqual(result.result["verdict"], "FAIL")
        self.assertEqual(result.required_failures, {("one", "deterministic", "format")})

    def test_interrupt_resume_requires_receipt_and_restores_same_task(self):
        task, _ = self.reach_run()
        worker = (
            "import os, sys; from v2.core import Controller; "
            "core = Controller(sys.argv[1], clock=lambda: 1800000000); "
            "reserved = core.reserve_attempt('workflow-1', int(sys.argv[2]), sys.argv[3], 'attempt-one', 'one'); "
            "os._exit(23 if reserved['created'] else 24)"
        )
        child = subprocess.run([sys.executable, "-B", "-c", worker, str(self.root), str(self.revision()), task["task_id"]],
                               capture_output=True, timeout=15, check=False)
        self.assertEqual(child.returncode, 23, child.stderr.decode(errors="replace"))
        self.core.advance("workflow-1", self.revision(), "INTERRUPTED")
        paused = self.core.publish_report("workflow-1", self.revision())
        self.core = self.controller()
        checkpoint = paused["checkpoint"]
        approval = self.core.approve_resume("workflow-1", checkpoint, self.source)
        self.core.resume("workflow-1", checkpoint, approval)
        self.assertEqual(self.core.snapshot("workflow-1")["workflow"]["node"], "recover")
        with self.assertRaisesRegex(ContractError, "REQUEST_OUTCOME_UNCONFIRMED"):
            self.core.advance("workflow-1", self.revision(), "RESTORED", facts={"validated_cursor_and_child_termination"})
        self.core.settle_attempt("attempt-one", self.receipt())
        restored = self.core.advance("workflow-1", self.revision(), "RESTORED", facts={"validated_cursor_and_child_termination"})
        self.assertEqual(restored["workflow"]["active_task"], task["task_id"])
        self.assertFalse(self.reserve(task)["created"])
        self.assertEqual(self.core.resume("workflow-1", checkpoint, approval)["checkpoint"], restored["checkpoint"])

    def test_approved_retry_keeps_slot_and_stops_on_repeated_error(self):
        task, _ = self.reach_run()
        slot = self.reserve(task)["attempt"]["slot"]
        receipt = self.receipt(state="rejected", code="RATE_LIMIT")
        self.core.settle_attempt("attempt-one", receipt)
        approval = self.core.approve_retry("workflow-1", "attempt-one")
        with self.assertRaisesRegex(ContractError, "RETRY_NOT_DUE"):
            self.core.advance("workflow-1", self.revision(), "RETRY_CANDIDATE", slot=slot)
        self.now += 5
        self.core.advance("workflow-1", self.revision(), "RETRY_CANDIDATE", slot=slot)
        self.core.advance("workflow-1", self.revision(), "RETRY_RUNTIME", slot=slot, facts={"safe_retry_admitted"})
        res = self.core.reserve_attempt("workflow-1", self.revision(), task["task_id"], "attempt-two", "one",
                                        retry_approval=approval)
        self.assertEqual((res["attempt"]["number"], res["attempt"]["slot"]), (2, slot))
        stopped = self.core.settle_attempt("attempt-two", receipt)
        self.assertEqual(stopped["workflow"]["status"], "STOPPED")
        decision = stopped["workflow"]["stop_decision"]
        self.assertEqual((decision["code"], decision["attempt_number"]), ("REPEATED_FAILURE", 2))
        envelope = self.core.artifacts.read_json(decision["receipt_ref"])
        self.assertEqual(envelope["budget_at_start"]["counters"]["runtime_launches"], 2)
        self.assertEqual(self.core.settle_attempt("attempt-two", receipt), stopped)
        with self.assertRaisesRegex(ContractError, "REPEATED_FAILURE"):
            self.core.approve_retry("workflow-1", "attempt-two")

    def test_unknown_receipt_blocks_until_bound_reconciliation(self):
        task, _ = self.reach_run()
        started = self.reserve(task)["attempt"]
        paused = self.core.settle_attempt("attempt-one", self.receipt(state="unknown", end="unconfirmed"))
        self.assertEqual(paused["workflow"]["status"], "BLOCKED")
        old_ref = paused["workflow"]["stop_decision"]["receipt_ref"]
        self.core = self.controller()
        approval = self.core.approve_resume("workflow-1", paused["checkpoint"], self.source)
        with self.assertRaisesRegex(ContractError, "REQUEST_OUTCOME_UNCONFIRMED"):
            self.core.resume("workflow-1", paused["checkpoint"], approval)
        final = self.receipt()
        binding = {k: started[k] for k in ("slot", "input_sha256", "number")}
        recovered = {"attempt_id": started["id"], **binding, "observed_receipt": final}
        wrong = self.core.artifacts.capture("recovery", encoded(recovered | {"number": 2}).encode())
        with self.assertRaisesRegex(ContractError, "BINDING_CHANGED"):
            self.core.reconcile_attempt("attempt-one", final, wrong)
        proof = self.core.artifacts.capture("recovery", encoded(recovered).encode())
        current = self.core.reconcile_attempt("attempt-one", final, proof)
        approval = self.core.approve_resume("workflow-1", current["checkpoint"], proof)
        self.core.resume("workflow-1", current["checkpoint"], approval)
        self.core.advance("workflow-1", self.revision(), "RESTORED", facts={"validated_cursor_and_child_termination"})
        existing = self.reserve(task)
        self.assertFalse(existing["created"])
        self.assertEqual(existing["attempt"]["prior_receipt_ref"], old_ref)
        self.assertEqual(existing["attempt"]["receipt"], final)

    def test_valid_processed_result_cannot_be_retried(self):
        task, _ = self.reach_run()
        slot = self.reserve(task)["attempt"]["slot"]
        self.core.settle_attempt("attempt-one", self.receipt(code="VALID_FAILURE_OBSERVED"))
        with self.assertRaisesRegex(ContractError, "RETRY_NOT_AUTHORIZED"):
            self.core.approve_retry("workflow-1", "attempt-one")
        with self.assertRaisesRegex(ContractError, "RETRY_NOT_AUTHORIZED"):
            self.core.advance("workflow-1", self.revision(), "RETRY_CANDIDATE", slot=slot)

    def test_incomplete_batch_cannot_pass_by_reporting_one_case(self):
        task, _ = self.reach_run()
        self.reserve(task)
        self.core.settle_attempt("attempt-one", self.receipt())
        _, submission = self.submit(task)
        with self.assertRaisesRegex(ContractError, "EVIDENCE_UNAVAILABLE"):
            self.core.finish_task("workflow-1", self.revision(), task["task_id"], submission)
        self.assertEqual(self.core.snapshot("workflow-1")["workflow"]["node"], "run")

    def test_receipt_mutation_does_not_unlock_another_start(self):
        task, _ = self.reach_run()
        self.reserve(task)
        self.core.settle_attempt("attempt-one", self.receipt())
        with self.core.state.transaction() as db:
            row = self.core._read(db, "attempts", "attempt-one")
            row["receipt"]["usage"]["tokens"] = 0
            db.execute("UPDATE attempts SET data=? WHERE id=?", (encoded(row), row["id"]))
        with self.assertRaisesRegex(ContractError, "EVIDENCE_CHANGED"):
            self.reserve(task, "attempt-two", "two")
        self.assertEqual(self.core.snapshot("workflow-1")["workflow"]["status"], "STOPPED")

    def test_bad_result_schema_rolls_back_publication(self):
        self.begin()
        self.core.advance("workflow-1", self.revision(), "ADMITTED")
        task = self.start("qa.target.register", {"target_config_ref": self.source, "source_ref": self.source,
                                                   "source_metadata_ref": self.source}, "inspect")
        _, submission = self.submit(task)

        def broken(*args):
            good = accepted("REGISTERED", "registration_ref")(*args)
            return VerifiedOutcome(good.event, good.result | {"outputs": {}})

        self.core.verifiers["qa.target.register"] = broken
        with self.assertRaisesRegex(ContractError, "INVALID_FIELDS"):
            self.core.finish_task("workflow-1", self.revision(), task["task_id"], submission)
        self.assertEqual(self.core.snapshot("workflow-1")["workflow"]["node"], "inspect")

    def test_checkpoint_tamper_is_rejected_on_reopen(self):
        self.begin()
        with self.core.state.transaction() as db:
            db.execute("UPDATE checkpoints SET digest=?", ("0" * 64,))
        with self.assertRaisesRegex(ContractError, "CHECKPOINT_CHANGED"):
            self.controller().snapshot("workflow-1")

    def test_redaction_happens_before_hashing(self):
        ref = self.core.artifacts.capture("host_proposal", b"api_key: example-secret-value")
        captured = self.core.artifacts.read(ref)
        self.assertEqual(captured, b"api_key: [REDACTED]")
        self.assertNotIn(b"example-secret-value", (self.core.artifacts.root / ref["path"]).read_bytes())

    def test_built_in_registration_uses_v1_inventory_without_a_mock(self):
        config_path = "targets/inventory-fixture.yaml"
        metadata_path = "tests/fixtures/registration/source-metadata.json"
        target = {"target_id": "inventory-fixture", "original_source": "tests/fixtures/registration/package",
                  "source_metadata": metadata_path}
        package = register_package(REPOSITORY, "inventory-fixture", target)
        self.core = Controller(self.root, read_roots={"project": REPOSITORY}, clock=lambda: self.now)
        self.core.open_campaign("campaign-1", "approved-scope-1", "inventory-fixture")
        self.core.open_workflow("campaign-1", "workflow-1", "start-1", "qa.workflow.run", "full")
        self.core.advance("workflow-1", self.revision(), "ADMITTED")

        def bound(path, kind):
            raw = (REPOSITORY / path).read_bytes()
            return {"root_id": "project", "path": path, "kind": kind, "sha256": sha256(raw), "size_bytes": len(raw)}

        source = self.core.artifacts.capture("source_manifest", encoded({"path": target["original_source"],
                                              "manifest_sha256": package.inventory["manifest_sha256"]}).encode("utf-8"))
        task = self.request("qa.target.register", {"target_config_ref": bound(config_path, "target_config"),
                                                    "source_metadata_ref": bound(metadata_path, "source_metadata"),
                                                    "source_ref": source})
        task["scope"]["target_id"] = "inventory-fixture"
        task["binding_sha256"] = binding_hash(task)
        self.core.register_task("workflow-1", self.revision(), "inspect", task)
        output = self.finish(task, "registration_ref")
        self.assertEqual(self.core.artifacts.read_json(output)["manifest_sha256"], package.inventory["manifest_sha256"])

    def test_codex_manager_handoff_and_collection_stay_proposals(self):
        self.begin()
        self.core.advance("workflow-1", self.revision(), "ADMITTED")
        task = self.start("qa.target.register", {"target_config_ref": self.source, "source_ref": self.source,
                                                   "source_metadata_ref": self.source}, "inspect")
        registration = self.finish(task, "registration_ref")
        self.core.advance("workflow-1", self.revision(), "DRAFT_NEEDED")
        skill_path = REPOSITORY / "v2/skills/qa-plan-authoring/SKILL.md"
        skill = self.core.artifacts.capture("skill", skill_path.read_bytes())
        packet = {"schema_version": 1, "command_id": "qa.plan.draft", "payload": {"schema_version": 1,
                  "target_id": "fixture", "skill_id": "fixture", "untrusted_source_excerpts": [], "regressions": []}}
        ref = self.core.artifacts.capture("manager_context", encoded(packet).encode())
        draft = self.request("qa.plan.draft", {"registration_ref": registration, "skill_id": "fixture", "excerpts": [],
                             "regression_refs": [], "manager_context_ref": ref}, bindings={"skill_refs": [skill]})
        self.core.register_task("workflow-1", self.revision(), "draft", draft)
        adapter = CodexHostAdapter(self.core, draft["task_id"])
        handoff = adapter.prepare()
        self.assertIn(b"test-design.md", handoff.stdin)
        self.assertNotIn(b"candidate-policy.md", handoff.stdin)
        self.assertNotIn(b"judge.md", handoff.stdin)

        def trace(item):
            return "\n".join(map(encoded, ({"type": "thread.started"}, {"type": "turn.started"},
                                             {"type": "item.completed", "item": item}, {"type": "turn.completed"}))).encode()

        bad = adapter.collect(handoff, stdout=trace({"type": "command_execution"}), stderr=b"", exit_code=0)
        self.assertEqual((bad["status"], bad["reason"]), ("FAILED", "CODEX_HOST_ACTION_NOT_ALLOWED"))
        self.assertTrue(self.core.artifacts.read(bad["evidence_refs"][0]))
        proposal = {"schema_version": 1, "requirements": [{}], "cases": [{}]}
        good = adapter.collect(handoff, stdout=trace({"type": "agent_message", "text": encoded(proposal)}),
                               stderr=b"", exit_code=0)
        self.assertEqual(good["status"], "SUBMITTED")
        self.assertIsNone(HostAdapter(self.core, draft["task_id"]).result())
        self.assertEqual(self.core.snapshot("workflow-1")["workflow"]["node"], "plan_draft")

    def test_judge_instruction_profile_is_byte_bound(self):
        from runners.judge_rubric import CRITERIA_POLARITY_INSTRUCTIONS, EVIDENCE_REVIEW_INSTRUCTIONS

        guide = b"Approved supplementary guidance."
        ref = self.core.artifacts.capture("judge_guidance", guide)
        expected = EVIDENCE_REVIEW_INSTRUCTIONS + CRITERIA_POLARITY_INSTRUCTIONS + "\n\n" + guide.decode()
        profile = {"variant": "evidence_review", "polarity": True, "guidance_ref": ref,
                   "instruction_sha256": sha256(expected.encode())}
        self.assertEqual(judge_instructions(profile, self.core.artifacts), expected)
        with self.assertRaisesRegex(ContractError, "PROFILE_MISMATCH"):
            judge_instructions(profile | {"polarity": False}, self.core.artifacts)


class DefinitionTests(unittest.TestCase):
    def test_manager_document_graph_rejects_cycle_missing_reference_and_contract_drift(self):
        library = ManagerLibrary(Definitions.load())
        self.assertEqual(library.validate()["commands"], 15)
        reader = Path.read_text
        changes = (
            ("test-design.md", lambda raw: raw + "\n[cycle](../skills/qa-plan-authoring/SKILL.md)\n", "DOCUMENT_REFERENCE_CYCLE"),
            ("test-design.md", lambda raw: raw + "\n[missing](missing.md)\n", "MISSING_DOCUMENT_REFERENCE"),
            ("qa.target.register.md", lambda raw: raw.replace('outputs: ["registration_ref"]', 'outputs: ["wrong_ref"]'),
             "DOCUMENT_CONTRACT_MISMATCH"),
            ("qa.runtime.run.md", lambda raw: raw.replace('"run.target","write.record"',
                                                         '"run.target","write.record","infer.judge"'),
             "DOCUMENT_ROLE_OVERLAP"),
        )
        for filename, edit, code in changes:
            def modified(path, *args, **kwargs):
                raw = reader(path, *args, **kwargs)
                return edit(raw) if path.name == filename else raw

            with self.subTest(code=code), patch.object(Path, "read_text", modified), self.assertRaisesRegex(ContractError, code):
                library.validate()

    def test_target_projection_has_no_manager_or_expected_data(self):
        case = {"test_id": "fixture", "input": "Improve this user prompt.", "expected": {"secret": "rubric sentinel"},
                "judge_profile_ref": "manager-only sentinel"}
        self.assertEqual(target_prompt("fixture-skill", case), b"$fixture-skill\n\nImprove this user prompt.")

    def test_registry_and_invalid_transition_cycle(self):
        definitions = Definitions.load()
        commands = {"schema_version": 1, "command_revision": 1, "commands": definitions.commands}
        broken = deepcopy(definitions.workflow)
        broken["nodes"]["inspect"]["transitions"].append(["UNBOUNDED", "init"])
        with self.assertRaisesRegex(ContractError, "UNCHARGED_CYCLE"):
            Definitions(commands, broken, definitions.policy)

    def test_registry_refuses_duplicate_yaml_key(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.yaml"
            path.write_text("schema_version: 1\nschema_version: 1\n", encoding="utf-8")
            with self.assertRaisesRegex(ContractError, "DUPLICATE_FIELD"):
                read_yaml(path)

    def test_task_schema_rejects_unknown_field_even_with_matching_hash(self):
        definitions = Definitions.load()
        request = {"schema_version": 1, "task_id": "task-" + "1" * 32, "command_id": "qa.target.register",
                   "command_revision": 1, "scope": {"qa_scope": "codex_runtime", "target_id": "fixture"},
                   "inputs": {"unregistered": "value"}, "bindings": {}, "approval_refs": [], "limits": {}, "requested_at": WHEN}
        request["binding_sha256"] = binding_hash(request)
        with self.assertRaisesRegex(ContractError, "INVALID_FIELDS"):
            validate_request(request, definitions)
