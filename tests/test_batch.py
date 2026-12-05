from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import run_qa
from runners import batch, codex_runner, preflight


class BatchTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.base = replace(run_qa.prepare("prompt-coach"), artifact_root=self.root / "artifacts")
        self.checks = {name: preflight.result("PASS", "Unit fixture") for name in preflight.COMMON_CHECKS}
        self.checks.update({
            "cmd": preflight.result("PASS", "Unit fixture"),
            "powershell": preflight.result("BLOCKED", "Unit fixture"),
            "sandbox_network": preflight.result("BLOCKED", "Unit fixture"),
            "environment_variables": {},
        })
        self.enterContext(patch.object(preflight, "inspect", return_value=self.checks))

    def fixture_runtime(self, request):
        if request.test_id == "FAIL":
            return batch.unrun(request, "FAIL", "Unit test verdict")
        outcome = batch.unrun(request, "PASS", "Unit test verdict")
        if request.test_id == "RETRY" and request.attempt == 1:
            return codex_runner.RunResult(outcome.run_id, "timeout", outcome.metadata_path, "BLOCKED")
        return outcome

    def test_independent_cases_continue_and_summary_counts_final_attempts(self):
        requests = [
            replace(self.base, test_id="FAIL"),
            replace(self.base, test_id="POWERSHELL", required_platform=sys.platform, required_tools=("powershell",)),
            replace(self.base, test_id="RETRY", max_attempts=2, retry_on=("timeout",)),
            replace(self.base, test_id="SKIP", skip_reason="Explicit unit fixture skip"),
        ]
        with (patch.object(batch.sys, "platform", "win32"),
              patch.object(codex_runner, "run", side_effect=self.fixture_runtime) as run):
            requests[1] = replace(requests[1], required_platform="win32")
            report, path = batch.run_batch(requests)
        self.assertEqual([call.args[0].test_id for call in run.call_args_list], ["FAIL", "RETRY", "RETRY"])
        self.assertEqual([call.args[0].attempt for call in run.call_args_list], [1, 1, 2])
        self.assertEqual(report["counts"], {
            "PASS": 1, "FAIL": 1, "BLOCKED": 1, "ERROR": 0, "INCONCLUSIVE": 0, "SKIPPED": 1,
        })
        self.assertEqual(report["exit_code"], 1)
        attempts = [attempt for case in report["cases"] for attempt in case["attempts"]]
        self.assertEqual(len(attempts), len({attempt["run_id"] for attempt in attempts}))
        self.assertEqual(json.loads(path.read_bytes()), report)
        self.assertTrue(path.with_name("report.md").is_file())

    def test_common_authentication_blocker_prevents_all_launches(self):
        self.checks["authentication"] = preflight.result("BLOCKED", "Unit fixture")
        with patch.object(codex_runner, "run") as run:
            report, _ = batch.run_batch([self.base, replace(self.base, test_id="SECOND")])
        run.assert_not_called()
        self.assertEqual(report["counts"]["BLOCKED"], 2)
        self.assertEqual(report["token_usage"]["launched_attempts"], 0)
        self.assertTrue(all(case["attempts"][0]["reason"] == ["authentication"] for case in report["cases"]))

    def test_dataset_validation_rejects_invalid_and_duplicate_cases(self):
        current = (run_qa.ROOT / "datasets/prompt-coach/smoke.jsonl").read_text(encoding="utf-8")
        path = self.root / "suite.jsonl"
        path.write_text(current + current, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "line 2.*Duplicate"):
            run_qa.load_cases(path)
        case = json.loads(current)
        case["timeout_seconds"] = True
        path.write_text(json.dumps(case), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "timeout_seconds"):
            run_qa.load_cases(path)
        case["timeout_seconds"] = 17
        case["test_id"] = "SECOND"
        path.write_text(current + json.dumps(case), encoding="utf-8")
        self.assertEqual([case["test_id"] for case in run_qa.load_cases(path)], ["PC-SMOKE-001", "SECOND"])
