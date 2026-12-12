"""Exercise the regression decision policy without creating runtime evidence."""

import unittest

from runners.regression import evaluate_case


def samples(run_id, statuses, *, engine="semantic", model="runtime-model", check_id="quality.conciseness"):
    return [{"run_id": run_id, "response_sha256": run_id, "judge_status": "COMPLETED", "judge_model": "judge-model",
             "profile": {"observed_model": model, "observed_cli_version": "cli-version", "auth_mode": "api-key",
                         "settings_sha256": "same-settings"},
             "runtime": "PASS", "verdict": status,
             "checks": [{"engine": engine, "check_id": check_id, "status": status, "required": True,
                         "reason": "JUDGES_DISAGREE" if status == "INCONCLUSIVE" else "OBSERVED"}]}
            for status in statuses]


def compare(first=("PASS", "PASS"), second=("PASS", "PASS"), *, engine="semantic", model="runtime-model",
            baseline=("PASS", "PASS"), check_id="quality.conciseness"):
    options = {"engine": engine, "check_id": check_id}
    return evaluate_case("test", "boundary", baseline[0], [
        {"baseline": samples("b1", baseline, **options), "candidate": samples("c1", first, model=model, **options)},
        {"baseline": samples("b2", baseline, **options), "candidate": samples("c2", second, model=model, **options)},
    ])


class RegressionDecisionTests(unittest.TestCase):
    def test_confirmed_repair_and_repeatable_pass(self):
        self.assertEqual(compare()["status"], "PASS")
        repaired = compare(baseline=("FAIL", "FAIL"))
        self.assertEqual(repaired["status"], "PASS")
        self.assertEqual(repaired["changes"][0]["change"], "IMPROVED")

    def test_repeatable_new_failure_and_quality_loss(self):
        for engine, check_id, expected in (("semantic", "quality.conciseness", "QUALITY_DEGRADATION"),
                                           ("semantic", "assert-format", "NEW_FAILURE"),
                                           ("deterministic", "required-tool", "NEW_FAILURE")):
            with self.subTest(check_id=check_id):
                outcome = compare(("FAIL", "FAIL"), ("FAIL", "FAIL"), engine=engine, check_id=check_id)
                self.assertEqual((outcome["status"], outcome["comparison"]), ("FAIL", "REGRESSION"))
                self.assertEqual(outcome["changes"][0]["change"], expected)

    def test_evaluator_disagreement_differs_from_runtime_variation(self):
        judge = compare(("PASS", "INCONCLUSIVE"))
        self.assertEqual((judge["status"], judge["comparison"]), ("INCONCLUSIVE", "UNSTABLE"))
        self.assertEqual(judge["changes"][0]["change"], "JUDGE_DISAGREEMENT")
        runtime = compare(("FAIL", "FAIL"))
        self.assertEqual((runtime["status"], runtime["comparison"]), ("FAIL", "UNSTABLE"))
        self.assertEqual(runtime["changes"][0]["change"], "VARIATION_ACROSS_RUNS")

    def test_profile_mismatch_or_required_block_prevents_pass(self):
        incompatible = compare(model="other-model")
        self.assertEqual((incompatible["status"], incompatible["comparison"]), ("INCONCLUSIVE", "UNAVAILABLE"))
        self.assertEqual(incompatible["comparison_reason"], "PROFILE_MISMATCH")
        blocked = samples("c1", ("BLOCKED", "BLOCKED"))
        for sample in blocked:
            sample.update(runtime="BLOCKED", judge_status=None)
        result = evaluate_case("test", "regression", "PASS", [
            {"baseline": samples("b1", ("PASS", "PASS")), "candidate": blocked},
            {"baseline": samples("b2", ("PASS", "PASS")), "candidate": samples("c2", ("PASS", "PASS"))},
        ])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue(result["newly_blocked"])
