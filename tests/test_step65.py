"""Exercise STEP 6.5 using local child processes and loopback telemetry."""

from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from runtime_fixture import app_server, send_fixture_telemetry


VERSION = "0.0.0-step65-fixture"


def emit(event):
    print(json.dumps(event), flush=True)


def fixture(mode, args):
    if args == ["--version"]:
        if mode == "slow-version":
            print("Partial version", flush=True)
            time.sleep(10)
        print(f"codex-cli {VERSION}")
        return 0
    if args[0] == "app-server":
        return app_server()
    sys.stdin.buffer.read()
    emit({"type": "thread.started", "thread_id": "step65-fixture"})
    if mode in {"auth", "network"}:
        error = ({"status_code": 401, "message": "Unauthorized"} if mode == "auth"
                 else {"code": "ECONNRESET", "message": "Connection interrupted"})
        emit({"type": "turn.failed", "error": error})
        return 1
    skill, = Path(".agents/skills").iterdir()
    points = []
    for status in (("ok", "error") if mode == "conflict" else ("ok",)):
        tags = {"skill": skill.name, "status": status, "invoke_type": "explicit", "model_slug": "local-fixture"}
        points.append({"asInt": "1", "attributes": [
            {"key": key, "value": {"stringValue": value}} for key, value in tags.items()
        ]})
    payload = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [
        {"name": "codex.skill.injected", "sum": {"dataPoints": points}},
    ]}]}]}
    send_fixture_telemetry(args, payload)
    if mode == "timeout":
        time.sleep(12)
        return 3
    if mode == "powershell":
        emit({"type": "item.completed", "item": {"type": "command_execution", "id": "ps",
              "command": "powershell.exe -NoProfile", "status": "failed", "exit_code": -65536,
              "aggregated_output": "Provider initialization failed: 0x8009001D"}})
    answer = {
        "sections": "# First\n~~~\n# Example\n~~~\n## Second",
        "section-failure": "# Second\n# First\n# First",
        "schema": '{"items":[1,2]}',
        "schema-failure": '{"items":[true]}',
    }.get(mode, "Controlled answer")
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": answer}})
    emit({"type": "turn.completed"})
    Path(args[args.index("--output-last-message") + 1]).write_text(answer, encoding="utf-8")
    if mode == "alter-workspace":
        Path("observed-workspace-change.txt").write_text("fixture", encoding="utf-8")
    if mode == "corrupt":
        print('{"type":"item.completed","item":{"type":"agent_message","text":true}}', flush=True)
        print('{"type":', end="", flush=True)
    return 0


if __name__ == "__main__" and sys.argv[1:2] == ["--fixture"]:
    raise SystemExit(fixture(sys.argv[2], sys.argv[3:]))


import run_qa
from runners import batch, codex_runner as runner
from runners.budget import Limits
from runners.contracts import ContractError, expected_digest
from runners.integrity import json_sha256, sha256
from runners.rule_evaluation import evaluate_run


class Step65Tests(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qa65-")))
        self.destination = Path(os.environ.get("PLUGIN_QA_STEP65_TEST_ARTIFACTS", scratch)).resolve()
        self.base = replace(run_qa.prepare("prompt-coach"), response_contains=("Controlled answer",),
                            verified_version=VERSION)
        self.enterContext(patch.dict(os.environ, {"CODEX_API_KEY": "step65-local-placeholder",
                                                  "PLUGIN_QA_CAPTURE_TELEMETRY": "1"}))
        self.enterContext(patch.object(runner, "windows_has_user_skills", return_value=False))
        self.enterContext(patch.object(runner, "windows_codex_home", return_value=scratch / "codex"))

    def execute(self, mode, *requests, recover=False):
        root = self.destination / ("recovery" if recover else mode)
        selected = [replace(request, artifact_root=root) for request in requests or (self.base,)]
        cli = [sys.executable, str(Path(__file__).resolve()), "--fixture", mode]
        real_launch = runner.launch
        self.first_evidence = {}

        def recovering_launch(command, *args):
            if not self.first_evidence and any(root.glob("metadata/*/run_metadata.json")):
                self.first_evidence = {
                    path: path.read_bytes()
                    for pattern in ("traces/*/*", "metadata/*/run_metadata.json", "metadata/*/evidence-index.json")
                    for path in root.glob(pattern)
                }
                command = [*command[:3], "pass", *command[4:]]
            return real_launch(command, *args)

        with patch.object(runner, "resolve_executable", return_value=cli):
            if recover:
                with patch.object(runner, "launch", side_effect=recovering_launch):
                    report, _ = batch.run_batch(selected)
            else:
                report, _ = batch.run_batch(selected)
        self.assertEqual(report["cost"], "NOT_OBSERVABLE")
        return report

    def first(self, report, case=0):
        return report["cases"][case]["attempts"][0]

    def test_injection_pass_then_model_timeout(self):
        report = self.execute("timeout", replace(self.base, limits=Limits(model_seconds=2)))
        attempt = self.first(report)
        self.assertEqual((report["exit_code"], attempt["execution_status"], attempt["verdict"]), (1, "timeout", "BLOCKED"))
        self.assertEqual(attempt["checks"]["skill_injection"], "PASS")
        self.assertEqual(attempt["checks"]["final_response"], "NOT_OBSERVABLE")
        self.assertEqual(attempt["budget"]["model_timeout_seconds"], 2)
        self.assertEqual(attempt["error_categories"], ["TIMEOUT"])
        self.assertEqual(report["plugin_function_failures"], 0)

    def test_conflicting_injection_is_inconclusive(self):
        report = self.execute("conflict")
        attempt = self.first(report)
        self.assertEqual(attempt["checks"]["skill_injection"], "INCONCLUSIVE")
        self.assertEqual(attempt["error_categories"], ["SKILL_INJECTION_CONFLICT"])
        self.assertEqual((report["exit_code"], attempt["verdict"], report["plugin_function_failures"]), (1, "INCONCLUSIVE", 0))

    def test_http_401_blocks_remaining_cases_and_retry(self):
        report = self.execute("auth", replace(self.base, max_attempts=2, retry_on=("transient_network_error",)),
                              replace(self.base, test_id="NEXT"))
        self.assertEqual(report["token_usage"]["launched_attempts"], 1)
        self.assertEqual(report["counts"]["BLOCKED"], 2)
        self.assertEqual(report["plugin_function_failures"], 0)
        self.assertEqual(self.first(report)["execution_status"], "authentication_failed")
        self.assertEqual([self.first(report, i)["error_categories"] for i in range(2)], [["AUTH"], ["AUTH"]])

    def test_network_recovery_retains_evidence(self):
        report = self.execute("network", replace(self.base, max_attempts=2, retry_on=("transient_network_error",)),
                              recover=True)
        case = report["cases"][0]
        first, retry = case["attempts"]
        self.assertEqual((first["verdict"], first["error_categories"]), ("BLOCKED", ["NETWORK"]))
        self.assertIs(first["termination_confirmed"], True)
        self.assertEqual(case["first_failure_run_id"], first["run_id"])
        self.assertEqual(retry["previous_run_id"], first["run_id"])
        self.assertEqual((report["exit_code"], retry["verdict"], case["recovered"]), (0, "PASS", True))
        self.assertEqual(report["plugin_function_failures"], 0)
        self.assertTrue(self.first_evidence)
        for path, data in self.first_evidence.items():
            self.assertEqual(path.read_bytes(), data)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell provider classification")
    def test_powershell_required_and_optional(self):
        report = self.execute("powershell", replace(self.base, required_tools=("powershell",)),
                              replace(self.base, test_id="OPTIONAL", optional_tools=("powershell",)))
        required, optional = (self.first(report, i) for i in range(2))
        self.assertEqual((required["verdict"], required["error_categories"]), ("BLOCKED", ["POWERSHELL_INIT"]))
        self.assertEqual(required["checks"]["required_tools"], {"powershell": "BLOCKED"})
        self.assertEqual((optional["verdict"], optional["checks"]["environment"]), ("PASS", "DEGRADED"))
        self.assertEqual(optional["warnings"], [{"category": "optional_tool_failed", "tool": "powershell"}])
        self.assertEqual(report["plugin_function_failures"], 0)

    def test_corrupt_stdout_preserved_as_evidence_error(self):
        report = self.execute("corrupt")
        attempt = self.first(report)
        self.assertEqual((report["exit_code"], attempt["exit_code"], attempt["verdict"]), (2, 0, "ERROR"))
        self.assertEqual(attempt["error_categories"], ["TRACE_SCHEMA"])
        metadata = json.loads(Path(attempt["artifact_paths"]["metadata"]).read_bytes())
        self.assertEqual(metadata["qa_evaluation"]["trace_errors"], [4, 5])
        self.assertTrue(Path(attempt["artifact_paths"]["stdout"]).read_bytes().endswith(b'{"type":'))
        self.assertEqual(report["plugin_function_failures"], 0)

    def test_budget_blocks_retry_and_following_case(self):
        limits = Limits(max_launches=1)
        report = self.execute("network", replace(self.base, limits=limits, max_attempts=2,
                                                  retry_on=("transient_network_error",)),
                              replace(self.base, test_id="NEXT", limits=limits))
        first, blocked_retry = report["cases"][0]["attempts"]
        self.assertEqual(first["error_categories"], ["NETWORK"])
        self.assertEqual(blocked_retry["previous_run_id"], first["run_id"])
        self.assertEqual(report["budget"]["launch_slots_used"], 1)
        self.assertEqual([entry["stage"] for entry in report["budget"]["blocked"]], ["launch_count"] * 2)
        self.assertEqual(report["counts"]["BLOCKED"], 2)
        self.assertFalse(report["cases"][0]["recovered"])

    def test_preflight_and_batch_time_limits(self):
        report = self.execute("slow-version", replace(self.base, limits=Limits(preflight_seconds=1)))
        self.assertEqual(self.first(report)["budget"]["exhausted_stage"], "preflight")
        self.assertEqual(report["budget"]["launch_slots_used"], 0)
        report = self.execute("pass", replace(self.base, limits=Limits(batch_seconds=1, cleanup_seconds=1)))
        self.assertEqual(self.first(report)["budget"]["exhausted_stage"], "batch_time")
        self.assertEqual(report["budget"]["launch_slots_used"], 0)

    def test_case_limit_stops_later_launches(self):
        request = replace(self.base, limits=Limits(max_cases=1))
        report = self.execute("case-limit", request, replace(request, test_id="NEXT"))
        self.assertEqual((self.first(report)["verdict"], self.first(report, 1)["verdict"]), ("PASS", "BLOCKED"))
        self.assertEqual(self.first(report, 1)["budget"]["exhausted_stage"], "case_count")
        self.assertEqual(report["budget"]["launch_slots_used"], 1)

    def test_response_sections_and_schema(self):
        sections = replace(self.base, response_contains=(), response_sections=("First", "Second"))
        schema = replace(self.base, response_contains=(), response_schema={
            "type": "object", "properties": {"items": {"type": "array", "items": {"type": "integer"}}},
            "required": ["items"], "additionalProperties": False,
        })
        for mode, request, axis, expected in (
            ("sections", sections, "response_structure", "PASS"),
            ("section-failure", sections, "response_structure", "FAIL"),
            ("schema", schema, "response_schema", "PASS"),
            ("schema-failure", schema, "response_schema", "FAIL"),
        ):
            with self.subTest(mode=mode):
                report = self.execute(mode, request)
                attempt = self.first(report)
                self.assertEqual(attempt["checks"][axis], expected)
                self.assertEqual(attempt["verdict"], expected)
                self.assertEqual(report["plugin_function_failures"], int(expected == "FAIL"))

    def test_dataset_validation_and_frozen_assertion_binding(self):
        path = run_qa.ROOT / "datasets/prompt-coach/smoke.jsonl"
        row, = run_qa.load_cases(path)
        expected = row["expected"]
        expected.update(response_sections=["First"], response_schema={"type": "object", "additionalProperties": False},
                        forbidden_tools=["cmd"])
        row["retry"] = {"max_attempts": 2, "on": ["timeout", "transient_network_error"]}
        run_qa.load_cases(path, json.dumps(row).encode())
        request = replace(self.base, response_contains=tuple(expected.get("response_contains", ())),
                          response_sections=("First",), response_schema=expected["response_schema"],
                          forbidden_tools=("cmd",))
        expected_digest(request, expected)
        for changed in (
            replace(request, response_sections=("Second",)),
            replace(request, response_schema={"type": "object", "additionalProperties": 0}),
            replace(request, forbidden_tools=()),
        ):
            with self.assertRaisesRegex(ContractError, "EXPECTATIONS_CHANGED"):
                expected_digest(changed, expected)
        expected["response_schema"] = {"type": "object", "$ref": "unsupported"}
        with self.assertRaisesRegex(ValueError, "Unsupported response_schema keywords"):
            run_qa.load_cases(path, json.dumps(row).encode())

    def rule_request(self, **rules):
        case, = run_qa.load_cases(self.base.prepared_inputs.dataset_path)
        case["expected"]["rules"] = [
            {"rule_id": f"check-{kind}", "kind": kind, "expected": expected}
            for kind, expected in rules.items()
        ]
        run_qa.validate_case(case)
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qa-rule-case-")))
        dataset = scratch / "cases.jsonl"
        raw = (json.dumps(case) + "\n").encode()
        dataset.write_bytes(raw)
        prepared = replace(self.base.prepared_inputs, expected_sha256=json_sha256(case["expected"]),
                           dataset_path=dataset, dataset_sha256=sha256(raw))
        return replace(self.base, rule_case=case, prepared_inputs=prepared, response_contains=())

    def test_rules_report_uses_observed_response_and_is_repeatable(self):
        request = self.rule_request(response_sections=["First", "Second"], response_contains="## Second",
                                    response_excludes="Forbidden", required_evidence="preflight")
        attempt = self.first(self.execute("sections", request))
        report = attempt["rule_evaluation"]
        self.assertEqual(report["verdict"], "PASS")
        self.assertTrue(all(item["status"] == "PASS" for item in report["rule_results"]))
        self.assertTrue(all({"rule_id", "status", "expected", "actual", "reason", "evidence_refs"} <= item.keys()
                            and item["evidence_refs"] for item in report["rule_results"]))
        root = Path(attempt["artifact_paths"]["metadata"]).parents[2]
        self.assertEqual(report, evaluate_run(root, attempt["run_id"], request.target_id, request.rule_case))

    def test_rule_failures_classify_plugin_violations(self):
        request = self.rule_request(response_sections=["First", "Second"], response_excludes="First",
                                    required_tool="nonexistent-tool")
        report = self.execute("section-failure", request)
        attempt = self.first(report)
        self.assertEqual((attempt["verdict"], attempt["plugin_function"], report["plugin_function_failures"]),
                         ("FAIL", "FAIL", 1))
        failed = {item["rule_id"]: item["category"] for item in attempt["rule_evaluation"]["rule_results"]
                  if item["status"] == "FAIL"}
        self.assertEqual(failed, {f"check-{kind}": "PLUGIN_INSTRUCTION" for kind in
                                  ("response_sections", "response_excludes", "required_tool")})

    def test_rule_json_format_passes_while_boolean_is_rejected_by_integer_schema(self):
        request = self.rule_request(response_format="json", response_schema={
            "type": "object", "properties": {"items": {"type": "array", "items": {"type": "integer"}}},
            "required": ["items"], "additionalProperties": False,
        })
        attempt = self.first(self.execute("schema-failure", request))
        statuses = {item["rule_id"]: item["status"] for item in attempt["rule_evaluation"]["rule_results"]}
        self.assertEqual((statuses["check-response_format"], statuses["check-response_schema"]), ("PASS", "FAIL"))
        self.assertEqual(self.first(self.execute("schema", request))["verdict"], "PASS")

    def test_rule_missing_and_changed_artifacts_are_not_plugin_failures(self):
        request = self.rule_request(response_format="single_line", response_contains="Controlled")
        attempt = self.first(self.execute("pass", request))
        response = Path(attempt["artifact_paths"]["response"])
        archived = response.with_suffix(".saved")
        response.rename(archived)
        root = Path(attempt["artifact_paths"]["metadata"]).parents[2]
        replay = evaluate_run(root, attempt["run_id"], request.target_id, request.rule_case)
        self.assertEqual((replay["verdict"], replay["error_categories"], replay["plugin_function"]),
                         ("INCONCLUSIVE", ["EVIDENCE_MISSING"], "NOT_OBSERVABLE"))
        archived.rename(response)
        response.write_bytes(response.read_bytes() + b"changed")
        replay = evaluate_run(root, attempt["run_id"], request.target_id, request.rule_case)
        self.assertEqual((replay["verdict"], replay["plugin_function"]), ("ERROR", "NOT_OBSERVABLE"))
        self.assertIn("EVIDENCE_INVALID", replay["error_categories"])

    def test_rule_auth_is_blocked_and_preserves_evidence_gaps(self):
        request = self.rule_request(response_contains="Controlled")
        attempt = self.first(self.execute("auth", request))
        rules = attempt["rule_evaluation"]
        self.assertEqual((rules["verdict"], rules["plugin_function"]), ("BLOCKED", "NOT_OBSERVABLE"))
        self.assertEqual(rules["rule_results"][0]["category"], "AUTH")
        self.assertIn("EVIDENCE_MISSING", rules["error_categories"])

    def test_rule_workspace_integrity_matches_run_integrity(self):
        request = self.rule_request(response_contains="Controlled")
        attempt = self.first(self.execute("alter-workspace", request))
        report = attempt["rule_evaluation"]
        results = {item["rule_id"]: item for item in report["rule_results"]}
        self.assertEqual((report["verdict"], report["plugin_function"]), ("ERROR", "NOT_OBSERVABLE"))
        self.assertEqual(results["original-integrity"]["status"], "PASS")
        self.assertEqual((results["execution-integrity"]["status"], results["execution-integrity"]["category"]),
                         ("FAIL", "INTEGRITY"))

    def test_rule_ids_and_preserved_case_binding(self):
        request = self.rule_request(response_contains="Controlled")
        expected = request.rule_case["expected"]
        expected_digest(request, expected)
        duplicate = {**expected, "rules": expected["rules"] * 2}
        with self.assertRaisesRegex(ContractError, "DUPLICATE_ID"):
            run_qa.validate_case({**request.rule_case, "expected": duplicate})
        attempt = self.first(self.execute("pass", request))
        root = Path(attempt["artifact_paths"]["metadata"]).parents[2]
        changed = {**request.rule_case, "expected": {**expected, "rules": [
            {"rule_id": "replacement", "kind": "response_contains", "expected": "different"}
        ]}}
        with self.assertRaisesRegex(ContractError, "CASE_MISMATCH"):
            evaluate_run(root, attempt["run_id"], request.target_id, changed)
