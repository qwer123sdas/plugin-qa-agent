"""Verify STEP 9.5 recovery behavior without provider calls."""

from dataclasses import replace
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import run_qa
from runners import batch, codex_runner, orchestrator, preflight, schedule, slot_import
from runners.budget import Limits, SpendingLimits, Exhausted
from runners.contracts import plan_id
from runners.integrity import json_sha256, read_regular, sha256
from runners.journal import Journal, write
from runners.judge_adapter import JudgeError
from runners.recovery import LaunchBlocked
import test_schedule


class ProfileTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows profile")
    def test_command_profile_and_preflight_contract(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        request = SimpleNamespace(sandbox_mode="read-only", windows_profile="mxc", preflight_path=root / "probe.json")
        argv = codex_runner.request_command(request, ["codex"], root, root / "answer")
        record = codex_runner.windows_profile_record(request, argv, "0.177.1")
        self.assertEqual((record["requested"], record["cli_argument"], record["applied"], record["consistency"]),
                         ("mxc", "mxc", "NOT_OBSERVABLE", "PASS"))
        self.assertIn('approval_policy="never"', argv)
        self.assertIn('shell_environment_policy.inherit="none"', argv)
        legacy = codex_runner.build_command(["codex"], root, root / "answer", "read-only")
        self.assertIn('windows.sandbox="elevated"', legacy)
        self.assertEqual(codex_runner.windows_profile_record(request, legacy, "0.177.1")["consistency"], "FAIL")
        write(request.preflight_path, {"windows_profile": {"status": "PASS", "config_read": "mxc",
                                                           "settings": preflight.command_settings(argv)},
                                       "sandbox_engine": {"status": "PASS"},
                                       "cli": {"detail": "codex-cli 0.177.1"}})
        preflight.require_mxc(request, argv, "0.177.1")
        with self.assertRaises(ValueError):
            preflight.require_mxc(request, legacy, "0.177.1")
        with self.assertRaises(ValueError):
            preflight.require_mxc(request, argv, "0.175.0")


class JournalRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.request = SimpleNamespace(artifact_root=self.root / "artifacts", limits=Limits(),
                                       test_id="first", reserved_run_id="runtime1", first_run_id=None,
                                       previous_run_id=None, attempt=1)
        self.journal = Journal(self.root, "batch-test", [self.request], SpendingLimits())

    def test_unknown_with_confirmed_child_exit_is_isolated(self):
        j = self.journal
        j.begin_runtime(self.request)
        with self.assertRaises(LaunchBlocked):
            j.verify_recovery(isolate_requests=True)
        attempt = {"launch_attempted": True, "process_started": True, "termination_confirmed": True,
                   "turn_completed": False, "token_usage": "NOT_OBSERVABLE", "cost_microusd": "NOT_OBSERVABLE"}
        j.end_runtime(self.request, attempt)
        exit_path = j.metadata / self.request.reserved_run_id / "integrity-process-exit.json"
        exit_path.parent.mkdir()
        write(exit_path, {"run_id": self.request.reserved_run_id, "termination_confirmed": True})
        self.assertEqual(j.verify_recovery(isolate_requests=True), {"first": self.request.reserved_run_id})
        with self.assertRaises(LaunchBlocked):
            j.verify_recovery()
        result = {"output": {"model": "judge", "payload": {}, "usage": {"total_tokens": 1}}}
        with patch.object(schedule, "judge_child", return_value=result) as worker:
            first = schedule.scheduled_judge(j, "judge", "independent", "instructions", {}, isolate_requests=True)
            second = schedule.scheduled_judge(j, "judge", "independent", "instructions", {}, isolate_requests=True)
        self.assertEqual(first, second)
        self.assertEqual(worker.call_count, 1)

    def test_rejected_attempt_is_immutable_and_retry_is_explicit(self):
        rejected = JudgeError("JUDGE_RATE_LIMIT", http_status=429, request_state="rejected")
        processed = {"output": {"model": "judge", "payload": {}, "usage": {"total_tokens": 1}}}
        args = self.journal, "judge", "logical", "instructions", {"input": "frozen"}
        with patch.object(schedule, "judge_child", side_effect=[rejected, processed]) as worker:
            for options in ({}, {"retry_limit": 2}, {"retry_rejected": True}):
                with self.assertRaises(JudgeError):
                    schedule.scheduled_judge(*args, **options)
            previous = (self.root / "judge-logical-receipt.json").read_bytes()
            self.assertEqual(worker.call_count, 1)
            schedule.scheduled_judge(*args, retry_limit=2, retry_rejected=True)
            schedule.scheduled_judge(*args, retry_limit=2, retry_rejected=True)
            self.assertEqual(worker.call_count, 2)
        self.assertEqual((self.root / "judge-logical-receipt.json").read_bytes(), previous)
        attempts = list(self.journal.calls())
        self.assertEqual({receipt["request_state"] for _, receipt in attempts}, {"processed", "rejected"})
        self.assertEqual({start["slot_id"] for start, _ in attempts}, {"logical"})

    def test_unknown_judge_never_receives_new_attempt(self):
        args = self.journal, "judge", "slot", "instructions", {}
        with patch.object(schedule, "judge_child", side_effect=JudgeError("JUDGE_TRANSPORT_ERROR")) as worker:
            for _ in range(2):
                with self.assertRaises(Exhausted):
                    schedule.scheduled_judge(*args, retry_limit=2, retry_rejected=True, isolate_requests=True)
            self.assertEqual(worker.call_count, 1)

    def test_approved_missing_judge_receipt_has_one_bound_replacement(self):
        journal = self.journal
        args = journal, "judge", "slot", "instructions", {}
        binding = json_sha256(["judge", "instructions", {}])
        journal.start_call("judge", "slot", input_sha256=binding, slot_id="slot")
        start = self.root / "judge-slot-start.json"
        timestamp = datetime.now(timezone.utc) - timedelta(hours=1)
        os.utime(start, (timestamp.timestamp(), timestamp.timestamp()))
        original = read_regular(start)
        with self.assertRaises(LaunchBlocked):
            journal.verify_recovery(isolate_requests=True)
        census = {"source": "Win32_Process", "process_count": 20, "original_start_sha256": sha256(original),
                  "original_start_written_utc": timestamp.isoformat(),
                  "observed_utc": datetime.now(timezone.utc).isoformat(), "python_processes": []}
        recovery_path = self.root / "judge-slot-recovery.json"
        recovery = {"approval": "one_replacement", "original_slot_id": "slot"}
        write(recovery_path, {**recovery, "windows_worker_census": {
            **census, "python_processes": [{"command_line_observed": True, "created_utc": timestamp.isoformat()}],
        }})
        with self.assertRaises(LaunchBlocked):
            journal.verify_recovery(isolate_requests=True)
        write(recovery_path, {**recovery, "windows_worker_census": census})
        with self.assertRaises(LaunchBlocked):
            journal.verify_recovery()
        with self.assertRaises(LaunchBlocked):
            schedule.scheduled_judge(journal, "judge", "slot", "changed", {}, isolate_requests=True)
        output = {"output": {"model": "judge", "payload": {}, "usage": {"total_tokens": 1}}}
        with patch.object(schedule, "judge_child", return_value=output) as worker:
            first = schedule.scheduled_judge(*args, isolate_requests=True)
            self.assertEqual(first, schedule.scheduled_judge(*args, isolate_requests=True))
            worker.assert_called_once()
        self.assertEqual(read_regular(start), original)
        self.assertIsNone(journal.receipt("judge", "slot"))
        self.assertEqual(journal.receipt("judge", json_sha256(["slot", 2]))["request_state"], "processed")


class IndependentRuntimeTest(unittest.TestCase):
    setUp = test_schedule.ScheduleTests.setUp
    cli = test_schedule.ScheduleTests.cli
    register = test_schedule.ScheduleTests.register

    def test_resume_skips_unknown_and_retains_completed_case(self):
        self.register()
        self.job.mkdir()
        journal = Journal(self.job, self.job.name, self.requests, SpendingLimits())
        first = replace(self.requests[0], reserved_run_id="uncertain")
        journal.begin_runtime(first)
        attempt = {"launch_attempted": True, "process_started": True, "termination_confirmed": True,
                   "turn_completed": False, "token_usage": "NOT_OBSERVABLE", "cost_microusd": "NOT_OBSERVABLE"}
        journal.end_runtime(first, attempt)
        proof = journal.metadata / first.reserved_run_id / "integrity-process-exit.json"
        proof.parent.mkdir()
        write(proof, {"run_id": first.reserved_run_id, "termination_confirmed": True})
        report, _ = batch.run_batch(self.requests, journal=journal, isolate_requests=True)
        self.assertEqual(report["quarantined"], {first.test_id: first.reserved_run_id})
        self.assertEqual(report["pending_cases"], [first.test_id])
        self.assertEqual(journal.load_case(self.requests[1].test_id)["verdict"], "PASS")
        resumed = Journal(self.job, self.job.name, self.requests, SpendingLimits())
        with patch.object(codex_runner, "run", side_effect=AssertionError("duplicate Runtime")):
            report, _ = batch.run_batch(self.requests, journal=resumed, isolate_requests=True)
        self.assertEqual(report["pending_cases"], [first.test_id])
        self.assertEqual(report["exit_code"], 1)


class PreservedIntegrationTests(unittest.TestCase):
    def test_import_rechecks_hashes_plan_and_judge_response(self):
        history = run_qa.ROOT / "artifacts/metadata"
        proof = history / "step9-3/paired/regression.json"
        project = history / "step9-4/project"
        plan = project / "frozen-plan.json"
        if not proof.is_file() or not plan.is_file() or os.name != "nt":
            self.skipTest("Requires the preserved STEP 9.3 Windows evidence archive")
        requests = run_qa.prepare_plan("prompt-coach", plan, plan_id(orchestrator.read(plan)), project)
        model = "gpt-5.4-2026-03-05"
        archived = slot_import.load(proof, read_regular(proof), requests, model, 2, "baseline")
        request = next(item for item in requests if item.test_id == "PC92-CONFLICT")
        runtime = archived.runtime(request, telemetry=True)
        evaluation = archived.evaluations[0]
        vote = next(case for case in evaluation["cases"] if case["test_id"] == request.test_id)["attempts"][0]["semantic"]
        output = archived.judge(request, runtime, 1, vote["judge_input_sha256"])
        self.assertEqual(output.model, model)
        self.assertTrue(output.payload["judgments"])
        with self.assertRaisesRegex(ValueError, "JUDGE_RUNTIME_BINDING_MISMATCH"):
            archived.judge(request, {**runtime, "run_id": "another-run"}, 1, vote["judge_input_sha256"])
        with self.assertRaisesRegex(ValueError, "RUNTIME_SETTINGS_MISMATCH"):
            archived.runtime(request, telemetry=False)
        candidate = slot_import.load(proof, read_regular(proof), requests, model, 1, "candidate")
        with self.assertRaisesRegex(ValueError, "RUNTIME_PLAN_MISMATCH"):
            candidate.runtime(request, telemetry=True)
        wrong = deepcopy(archived.batch_ref)
        wrong["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            slot_import.reference(archived.root, wrong, "batch", "batch.json")

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        directory = root / "artifacts/metadata/pipeline-import-fixture"
        directory.mkdir(parents=True)
        pipeline = orchestrator.Pipeline(project, directory, {"target": "prompt-coach", "judge_model": model})
        prepared = replace(request, artifact_root=root / "artifacts")
        with (patch.object(codex_runner, "run", side_effect=AssertionError("duplicate Runtime")),
              patch.object(preflight, "inspect", return_value={
                  name: preflight.result("BLOCKED", "Local import fixture") for name in preflight.COMMON_CHECKS
              })):
            for _ in range(2):
                report, journal = pipeline.runtime(
                    "round-2-baseline", [prepared], imports={request.test_id: (archived, prepared, runtime)}, isolate=True
                )
        self.assertEqual(report["cases"][0]["runtime_import"]["side"], "baseline")
        self.assertEqual(journal.runtime_launches(), 0)
