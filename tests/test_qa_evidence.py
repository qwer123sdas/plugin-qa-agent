import json
from pathlib import Path
import unittest

from runners.codex_runner import execution_status, parse_events
from runners.qa_evidence import evaluate, skill_injection


STEP4 = Path(__file__).resolve().parents[1] / "artifacts"
STEP4_RUN = "8d3e35d9fb944a81b5e7bf523fd33d15"


class EvidenceTests(unittest.TestCase):
    def test_windows_initialization_failure_is_policy_dependent(self):
        events = [
            {"type": "item.completed", "item": {
                "type": "command_execution", "id": "command",
                "command": '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command Read',
                "exit_code": -65536, "status": "failed", "aggregated_output": "8\x000\x000\x009\x000\x000\x001\x00d\x00",
            }},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
            {"type": "turn.completed"},
        ]
        optional = evaluate(events, "exited_zero", "PASS", "answer\n", (), True, ("answer",))
        self.assertEqual(optional["verdict"], "PASS")
        self.assertEqual(optional["checks"]["optional_tools"], {"powershell": "FAIL"})
        self.assertEqual(optional["warnings"], [{"category": "optional_tool_failed", "tool": "powershell"}])
        self.assertEqual(optional["checks"]["environment"], "DEGRADED")
        required = evaluate(events, "exited_zero", "PASS", "answer\n", ("powershell",), True, ("answer",))
        self.assertEqual(required["checks"]["cli_execution"], "PASS")
        self.assertEqual(required["checks"]["required_tools"], {"powershell": "BLOCKED"})
        self.assertEqual(required["verdict"], "BLOCKED")
        self.assertEqual(required["command_executions"][0]["host_error"], "0x8009001D")

    def test_missing_evidence_never_implies_success(self):
        events = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
            {"type": "turn.completed"},
        ]
        result = evaluate(events, "exited_zero", "NOT_OBSERVABLE", "answer", ("cmd",), True, ("answer",))
        self.assertEqual(result["verdict"], "INCONCLUSIVE")
        self.assertEqual(result["checks"]["required_tools"]["cmd"], "NOT_OBSERVABLE")
        self.assertEqual(result["checks"]["final_response"], "PASS")

    def test_failed_response_validation_is_independent_of_execution(self):
        events = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
            {"type": "turn.completed"},
        ]
        result = evaluate(events, "exited_zero", "PASS", "answer", (), True, ("missing",))
        self.assertEqual(result["checks"]["cli_execution"], "PASS")
        self.assertEqual(result["checks"]["final_response"], "PASS")
        self.assertEqual(result["checks"]["expected_behavior"], "FAIL")
        self.assertEqual(result["verdict"], "FAIL")

    def test_required_command_failure_overrides_zero_cli_exit(self):
        events = [
            {"type": "item.completed", "item": {"type": "command_execution", "id": "cmd",
             "command": "cmd.exe /c type nonexistent.txt", "status": "failed", "exit_code": 1,
             "aggregated_output": "File not found"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
            {"type": "turn.completed"},
        ]
        result = evaluate(events, "exited_zero", "PASS", "answer", ("cmd",), True, ("answer",))
        self.assertEqual(result["checks"]["cli_execution"], "PASS")
        self.assertEqual(result["checks"]["required_tools"], {"cmd": "FAIL"})
        self.assertEqual(result["verdict"], "FAIL")

    def test_injection_error_is_not_inferred_from_model_text(self):
        rows = [
            {"name": "codex.skill.injected", "skill": "target", "invoke_type": "implicit", "status": "ok"},
            {"name": "codex.skill.injected", "skill": "target", "invoke_type": "explicit", "status": "error"},
        ]
        self.assertEqual(skill_injection(rows, "target")[0], "FAIL")
        self.assertEqual(skill_injection(rows[:1], "target")[0], "NOT_OBSERVABLE")

    def test_cmd_can_pass_with_trace_evidence(self):
        events = [
            {"type": "item.completed", "item": {"type": "command_execution", "id": "cmd",
             "command": "cmd.exe /c type preflight.txt", "status": "completed", "exit_code": 0}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
            {"type": "turn.completed"},
        ]
        result = evaluate(events, "exited_zero", "PASS", "answer", ("cmd",), True, ("answer",))
        self.assertEqual(result["verdict"], "PASS")

    @unittest.skipUnless((STEP4 / "traces" / STEP4_RUN / "trace.jsonl").is_file(), "STEP 4 evidence not present")
    def test_replay_step4_runtime_evidence(self):
        trace = STEP4 / "traces" / STEP4_RUN
        metadata = json.loads((STEP4 / "metadata" / STEP4_RUN / "run_metadata.json").read_bytes())
        parsed, errors = parse_events((trace / "trace.jsonl").read_bytes())
        status = execution_status(metadata["exit_code"], parsed, (trace / "stderr.log").read_bytes())
        rows = json.loads((trace / "telemetry.json").read_bytes())
        loading, _ = skill_injection(rows, metadata["target_id"])
        response = (STEP4 / "responses" / STEP4_RUN / "response.md").read_text(encoding="utf-8")
        events = [event for _, event in parsed]
        self.assertEqual(errors, [])
        self.assertEqual(loading, "PASS")
        required = evaluate(events, status, loading, response, ("powershell",), True)
        self.assertEqual(required["verdict"], "BLOCKED")
        self.assertEqual(required["checks"]["cli_execution"], "PASS")
        self.assertEqual(required["checks"]["final_response"], "PASS")
        self.assertEqual(required["command_executions"][0]["trace_line"], 5)
        optional = evaluate(events, status, loading, response, (), True)
        self.assertEqual(optional["verdict"], "INCONCLUSIVE")
        self.assertEqual(optional["checks"]["optional_tools"], {"powershell": "FAIL"})
