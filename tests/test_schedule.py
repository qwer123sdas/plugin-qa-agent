"""Exercise occurrence locks and recovery with real local children and mock Judge output."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import run_qa
from fixture_failure_evidence import preserve_failure
from runners import batch, codex_runner as runner, schedule
from runners.budget import Exhausted, SpendingLimits
from runners.journal import Journal, read
from runners.recovery import LaunchBlocked, execution_lock
import test_attempt_evidence as fixture
import test_contracts as contracts


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        destination = os.environ.get("PLUGIN_QA_SCHEDULE_TEST_ARTIFACTS")
        if destination:
            self.root = Path(destination).resolve() / self._testMethodName
            self.root.mkdir(parents=True)
        else:
            self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qa-schedule-")))
        for name in ("targets", "config", "source", "datasets", "workspace"):
            shutil.copytree(run_qa.ROOT / name, self.root / name)
        shutil.copyfile(run_qa.ROOT / "source-metadata.json", self.root / "source-metadata.json")
        (self.root / "artifacts").mkdir()
        self.dataset = self.root / contracts.RUNTIME
        rows = run_qa.load_cases(self.dataset)
        for row in rows:
            row.pop("required_tools", None)
            row["expected"]["response_contains"] = [fixture.RESPONSE]
        self.dataset.write_text("".join(json.dumps(row) + "\n" for row in rows[:2]), encoding="utf-8")
        config = self.root / "config/qa-config.yaml"
        config.write_text(config.read_text().replace("0.174.0", fixture.VERSION))
        self.spec_path = self.root / "spec.json"
        self.plan_path = self.root / "approved.json"
        self.enterContext(patch.dict(os.environ, {"CODEX_API_KEY": "local-schedule-fixture-placeholder",
                                                  "PLUGIN_QA_CAPTURE_TELEMETRY": "1"}))
        self.enterContext(patch.object(runner, "windows_has_user_skills", return_value=False))
        self.enterContext(patch.object(runner, "windows_codex_home", return_value=self.root / "local-fixture-home"))
        self.resolve = self.enterContext(patch.object(runner, "resolve_executable", return_value=self.cli("metered")))

    def cli(self, mode):
        return [sys.executable, str(Path(fixture.__file__).resolve()), "--fixture", mode]

    def register(self, spending=SpendingLimits(), *, retry=False, model=None):
        if retry:
            rows = run_qa.load_cases(self.dataset)
            rows[0].update(timeout_seconds=2, retry={"max_attempts": 2, "on": ["timeout"]})
            self.dataset.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        spec = contracts.ContractTests.spec(self, contracts.RUNTIME)
        self.spec_path.write_text(json.dumps(spec), encoding="utf-8")
        ref = run_qa.freeze_plan(contracts.TARGET, contracts.RUNTIME, self.spec_path, self.plan_path, self.root)
        self.requests = run_qa.prepare_plan(contracts.TARGET, self.plan_path, ref.plan_id, self.root)
        self.directory = schedule.location(self.root, contracts.TARGET, "test")
        start = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(microsecond=0).isoformat()
        self.definition = read(schedule.register(self.directory, contracts.TARGET, self.plan_path, ref.plan_id,
                                                 self.requests, start, 60, model, spending))
        self.job = self.directory / schedule.occurrence_id(self.definition, 0)

    def run_slot(self, slot=0, *, resume=False):
        return schedule.execute(self.root, self.directory, self.definition, slot, run_qa.prepare_plan, resume=resume)

    def test_duplicate_and_next_slot_and_stop(self):
        self.register()
        self.job.mkdir()
        with execution_lock(self.job / "job.lock"):
            script = "import sys; from pathlib import Path; from runners.recovery import execution_lock,LaunchBlocked\n" \
                     "try:\n with execution_lock(Path(sys.argv[1])): pass\nexcept LaunchBlocked: sys.exit(3)"
            result = subprocess.run([sys.executable, "-B", "-c", script, str(self.job / "job.lock")], timeout=10)
            self.assertEqual(result.returncode, 3)
            self.assertEqual(self.run_slot(), (self.job, 1))
        first, first_code = self.run_slot()
        self.assertEqual(first_code, 0)
        with patch.object(runner, "run", side_effect=AssertionError("duplicate runtime launch")):
            self.assertEqual(self.run_slot(), (first, first_code))
        second, second_code = self.run_slot(1)
        self.assertEqual(second_code, 0)
        self.assertNotEqual(read(first)["batch_id"], read(second)["batch_id"])
        self.assertEqual(read(first)["budget"]["tokens"]["observed"], 20)
        self.assertEqual(read(second)["budget"]["tokens"]["observed"], 20)
        schedule.stop(self.directory)
        with self.assertRaisesRegex(ValueError, "stopped"):
            self.run_slot(2)

    def test_resume_keeps_observed_budget_at_limit(self):
        self._resume_at_limit(10, False)

    def test_resume_keeps_observed_budget_over_limit(self):
        self._resume_at_limit(9, True)

    def _resume_at_limit(self, limit, exceeded):
        self.register(SpendingLimits("observed", max_tokens=limit))
        original = Journal.save_case

        def stop_after_case(journal, case):
            original(journal, case)
            raise KeyboardInterrupt

        with patch.object(Journal, "save_case", stop_after_case):
            previous, code = self.run_slot()
        self.assertEqual(code, 130)
        self.assertEqual(read(previous)["budget"]["tokens"]["observed"], 10)
        completed = list(self.job.glob("case-*.json"))[0]
        saved = completed.read_bytes()
        with patch.object(runner, "run", side_effect=AssertionError("budget should prevent launch")):
            current, code = self.run_slot(resume=True)
        self.assertEqual(code, 1)
        self.assertEqual(completed.read_bytes(), saved)
        result = read(current)
        self.assertEqual(Path(result["previous_revision"]), previous)
        self.assertEqual(result["budget"]["tokens"]["exceeded"], exceeded)
        self.assertIn("tokens", result["budget"]["exhausted"])
        self.assertEqual(result["budget"]["tokens"]["observed"], 10)
        report = read(Path(result["runtime_report"]))
        self.assertEqual(report["cases"][1]["attempts"][0]["budget"]["exhausted_stage"], "tokens")

    def test_resume_reuses_case_and_links_retry_for_confirmed_terminal_turn(self):
        self.register(retry=True)
        self.resolve.return_value = self.cli("metered-wait")
        original = Journal.end_runtime

        def stop_after_attempt(journal, request, record):
            original(journal, request, record)
            self.assertEqual(record["execution_status"], "timeout")
            self.assertTrue(record["termination_confirmed"])
            self.assertTrue(record["turn_completed"])
            raise KeyboardInterrupt

        with patch.object(Journal, "end_runtime", stop_after_attempt):
            previous, code = self.run_slot()
        self.assertEqual(code, 130)
        self.resolve.return_value = self.cli("metered")
        current, code = self.run_slot(resume=True)
        result = read(current)
        report = read(Path(result["runtime_report"]))
        first, retry = report["cases"][0]["attempts"]
        self.assertEqual(retry["previous_run_id"], first["run_id"])
        self.assertNotEqual(retry["run_id"], first["run_id"])
        self.assertEqual(result["budget"]["tokens"]["observed"], 30)
        self.assertEqual(Path(result["previous_revision"]), previous)

    def test_resume_continues_only_remaining_case(self):
        self.register()
        original = Journal.save_case

        def interrupt(journal, case):
            original(journal, case)
            raise KeyboardInterrupt

        with patch.object(Journal, "save_case", interrupt):
            _, code = self.run_slot()
        self.assertEqual(code, 130)
        with patch.object(runner, "run", wraps=runner.run) as launch:
            resumed, code = self.run_slot(resume=True)
        self.assertEqual(code, 0)
        self.assertEqual([call.args[0].test_id for call in launch.call_args_list], [self.requests[1].test_id])
        self.assertEqual(read(resumed)["budget"]["tokens"]["observed"], 20)

    def test_timeout_without_remote_completion_blocks_resume(self):
        self.register(retry=True)
        self.resolve.return_value = self.cli("wait")
        previous, code = self.run_slot()
        self.assertEqual(code, 1)
        result = read(previous)
        self.assertIn("request outcome unconfirmed", result["reason"])
        self.assertEqual(result["budget"]["tokens"]["unknown_calls"], 1)
        with patch.object(runner, "run", side_effect=AssertionError("unsafe retry")):
            current, code = self.run_slot(resume=True)
        self.assertEqual(code, 1)
        self.assertIn("request outcome unconfirmed", read(current)["reason"])

    def test_missing_usage_price_and_hard_limit(self):
        self.register(SpendingLimits("observed", max_tokens=100))
        self.resolve.return_value = self.cli("complete")
        path, _ = self.run_slot()
        result = read(path)
        self.assertEqual(result["budget"]["tokens"]["unknown_calls"], 1)
        report = read(Path(result["runtime_report"]))
        self.assertEqual(report["cases"][1]["attempts"][0]["budget"]["exhausted_stage"], "tokens_usage_unobservable")
        for spending, stage in (
            (SpendingLimits("strict", max_tokens=100), "runtime_tokens_precall_bound_unavailable"),
            (SpendingLimits("observed", max_cost_microusd=100), "runtime_price_unobservable"),
        ):
            fresh = self.directory / "fresh-budget"
            fresh.mkdir(exist_ok=True)
            journal = Journal(fresh, result["batch_id"], self.requests, spending)
            with self.assertRaisesRegex(Exhausted, stage):
                journal.budget.admit("runtime")

    def test_mock_judge_usage_is_shared_and_receipt_replayed(self):
        self.register(SpendingLimits("observed", max_tokens=25))
        path, code = self.run_slot()
        self.assertEqual(code, 0)
        journal = Journal(self.job, read(path)["batch_id"], self.requests, self.definition_spending())
        output = {"output": {"payload": {}, "model": "mock-judge", "usage": {"total_tokens": 6}}}
        with patch.object(schedule, "judge_child", return_value=output) as child:
            first = schedule.scheduled_judge(journal, "mock-judge", "a" * 32, "judge", {"input": "fixture"})
            repeated = schedule.scheduled_judge(journal, "mock-judge", "a" * 32, "judge", {"input": "fixture"})
            self.assertEqual(first, repeated)
            with self.assertRaisesRegex(Exhausted, "tokens"):
                schedule.scheduled_judge(journal, "mock-judge", "b" * 32, "judge", {})
            child.assert_called_once()
        self.assertEqual(journal.budget.summary()["tokens"]["observed"], 26)
        self.assertEqual(journal.budget.summary()["cost_microusd"]["observed"], "NOT_OBSERVABLE")

    def definition_spending(self):
        return SpendingLimits.load(self.definition["spending"])

    def test_unified_evaluation_shares_runtime_budget(self):
        with preserve_failure(run_qa.ROOT / "artifacts/metadata/local-test-failures", self.id(), self.root):
            self.check_unified_evaluation_shares_runtime_budget()

    def check_unified_evaluation_shares_runtime_budget(self):
        self.register(SpendingLimits("observed", max_tokens=25), model="mock-judge")

        def abstain(_model, _instructions, data, _timeout):
            ids = [*data["quality_criteria"], *(entry["assertion_id"] for entry in data["criteria"])]
            judgments = [{"assertion_id": key, "verdict": "INCONCLUSIVE", "rationale": "Local fixture abstention.",
                          "quotes": [], "execution_evidence_ids": []} for key in ids]
            return {"output": {"payload": {"judgments": judgments}, "model": "mock-judge",
                               "usage": {"total_tokens": 5}}}

        with patch.object(schedule, "judge_child", side_effect=abstain) as child:
            path, code = self.run_slot()
        result = read(path)
        self.assertEqual(code, 1, result)
        self.assertEqual(child.call_count, 1, {
            "status": result.get("status"), "reason": result.get("reason"), "budget": result["budget"],
        })
        evaluation = read(Path(result["evaluation_report"]))
        self.assertEqual(evaluation["budget"]["tokens"]["observed"], 25)
        self.assertIn("tokens", evaluation["budget"]["exhausted"])
        second = evaluation["cases"][1]["attempts"][0]
        self.assertEqual(second["semantic"]["budget_stage"], "tokens")
        self.assertEqual(second["verdict"], "BLOCKED")

    def test_judge_timeout_stops_local_child(self):
        spawn = subprocess.Popen
        children = []

        def sleeper(_command, **options):
            child = spawn([sys.executable, "-c", "import time; time.sleep(10)"], **options)
            children.append(child)
            return child

        with patch.object(schedule.subprocess, "Popen", side_effect=sleeper):
            with self.assertRaisesRegex(schedule.JudgeError, "JUDGE_TIMEOUT"):
                schedule.judge_child("mock-judge", "judge", {}, 0.2)
        self.assertIsNotNone(children[0].poll())

    def test_batch_deadline_includes_time_before_resume(self):
        self.register()
        with patch.object(batch, "run_batch", side_effect=KeyboardInterrupt):
            self.run_slot()
        marker = self.job / "job-start.json"
        started = read(marker)
        started["started_epoch"] -= self.requests[0].limits.batch_seconds
        marker.write_text(json.dumps(started), encoding="utf-8")
        with patch.object(runner, "run", side_effect=AssertionError("expired job launched")):
            path, code = self.run_slot(resume=True)
        self.assertEqual(code, 1)
        self.assertIn("batch_time", read(path)["budget"]["exhausted"])

    def test_hard_stop_preserves_partial_evidence_and_blocks_resume(self):
        self.register()
        script = """
import sys
from pathlib import Path
from unittest.mock import patch
import run_qa
from runners import codex_runner, schedule
root, directory, fixture_path = map(Path, sys.argv[1:])
with patch.object(codex_runner, "resolve_executable",
                  return_value=[sys.executable, str(fixture_path), "--fixture", "hard-wait"]), \\
     patch.object(codex_runner, "windows_has_user_skills", return_value=False), \\
     patch.object(codex_runner, "windows_codex_home", return_value=root / "local-fixture-home"):
    schedule.execute(root, directory, schedule.read(directory / "schedule.json"), 0, run_qa.prepare_plan)
"""
        with subprocess.Popen([sys.executable, "-B", "-c", script, str(self.root), str(self.directory),
                               fixture.__file__], stdout=subprocess.DEVNULL) as child:
            try:
                deadline = time.monotonic() + 15
                while not list(self.root.glob("artifacts/traces/*/partial-stdout.log")):
                    self.assertIsNone(child.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=10)
        # Windows may release the file lock after the killed process signals exit.
        deadline = time.monotonic() + 5
        while True:
            try:
                with execution_lock(self.job / "job.lock"):
                    break
            except LaunchBlocked:
                self.assertLess(time.monotonic(), deadline, "Terminated fixture still holds job.lock")
                time.sleep(0.05)
        with patch.object(runner, "run", side_effect=AssertionError("unsafe launch after hard stop")):
            path, code = self.run_slot(resume=True)
        self.assertEqual(code, 1)
        self.assertIn("termination unconfirmed", read(path)["reason"])
        self.assertEqual(len(list(self.job.glob("runtime-*-start.json"))), 1)
        self.assertEqual(read(path)["budget"]["tokens"]["unknown_calls"], 1)

    def test_resume_refuses_inputs_that_differ_from_registration(self):
        self.register()
        with patch.object(batch, "run_batch", side_effect=KeyboardInterrupt):
            self.run_slot()
        config = self.root / "config/qa-config.yaml"
        config.write_bytes(config.read_bytes() + b"\n# changed after registration\n")
        with patch.object(runner, "run", side_effect=AssertionError("unapproved change")):
            path, code = self.run_slot(resume=True)
        self.assertEqual(code, 1)
        self.assertIn("configuration changed", read(path)["reason"])
