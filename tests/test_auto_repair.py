"""Verify automatic repair admission and stop decisions."""

from pathlib import Path
from types import SimpleNamespace
import unittest

from runners.auto_repair import LoopControl, comparison_stop, failure_signature
from runners.budget import Exhausted, Limits, SpendingLimits
from runners.rule_evaluation import case_rules


class AutoRepairTests(unittest.TestCase):
    def test_required_reference_is_relative_markdown(self):
        def rules(path):
            return case_rules({"rules": [{"rule_id": "reference", "kind": "required_reference", "expected": path}]})

        self.assertEqual(rules("references/guide.md")[0].expected, "references/guide.md")
        for path in ("../guide.md", "/guide.md", "references/guide.py", "SKILL.md"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                rules(path)

    def test_regression_and_repeated_failure_stop_progress(self):
        def result(comparison="STABLE", change="IMPROVED", *, status="NOT_VERIFIED", blocked=False):
            return {"status": status, "cases": [{"comparison": comparison, "newly_blocked": blocked,
                                                "changes": [{"change": change}]}]}

        self.assertEqual(comparison_stop(result("REGRESSION"), "new", {"old"}), "NEW_REGRESSION")
        self.assertEqual(comparison_stop(result(blocked=True), "new", {"old"}), "NEW_REGRESSION")
        self.assertEqual(comparison_stop(result(status="VERIFIED"), "new", {"old"}), "ALL_REQUIRED_CHECKS_PASSED")
        self.assertEqual(comparison_stop(result("UNSTABLE"), "new", {"old"}), "QUALITY_IMPROVEMENT_UNCONFIRMED")
        self.assertEqual(comparison_stop(result(), "old", {"old"}), "REPEATED_FAILURE")
        self.assertEqual(comparison_stop(result(change="UNCHANGED"), "new", {"old"}), "NO_QUALITY_IMPROVEMENT")
        self.assertIsNone(comparison_stop(result(), "new", {"old"}))

    def test_failure_signature_ignores_execution_ids(self):
        check = {"required": True, "engine": "deterministic", "check_id": "reference", "status": "FAIL"}
        evaluation = {"cases": [{"test_id": "case", "attempts": [{"run_id": "first", "checks": [check]}]}]}
        fingerprint = failure_signature(evaluation)
        evaluation["cases"][0]["attempts"][0]["run_id"] = "second"
        self.assertEqual(failure_signature(evaluation), fingerprint)
        check["status"] = "PASS"
        self.assertNotEqual(failure_signature(evaluation), fingerprint)

    def test_runtime_retries_do_not_count_unlaunched_attempts_and_share_usage(self):
        control = LoopControl(Path("."), Limits(), SpendingLimits(mode="observed", max_tokens=15), 30)
        request = SimpleNamespace(attempt=2)
        record = {"launch_attempted": False, "run_id": "run", "turn_completed": True,
                  "token_usage": {"input_tokens": 10, "output_tokens": 5}, "cost_microusd": "NOT_OBSERVABLE"}
        control.record_runtime(request, record)
        self.assertEqual(control.runtime_retries, 0)
        control.record_runtime(request, {**record, "launch_attempted": True})
        self.assertEqual(control.runtime_retries, 1)
        with self.assertRaises(Exhausted):
            control.admit("repair")
        self.assertEqual(control.exhausted_stage, "tokens")

    def test_price_limit_holds_before_unpriced_call(self):
        control = LoopControl(Path("."), Limits(), SpendingLimits(mode="observed", max_cost_microusd=1), 30)
        with self.assertRaises(Exhausted):
            control.admit("runtime")
        self.assertEqual(control.exhausted_stage, "runtime_price_unobservable")

    def test_deadline_holds_before_model_call(self):
        control = LoopControl(Path("."), Limits(), SpendingLimits(), 0)
        with self.assertRaises(Exhausted):
            control.model_call("judge", "test-model", "Judge", {})
        self.assertEqual(control.exhausted_stage, "batch_time")
