from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from runners.budget import Exhausted
from runners.contracts import ContractError
from runners.execution_contract import ExecutionContract
from runners.integrity import json_sha256, sha256
from runners.journal import write
from runners.orchestrator import priority_outcome
from runners.schedule import scheduled_judge
from runners.slot_import import judge_receipt
from runners.windows_case import verify_powershell_read


class ExecutionContractTests(unittest.TestCase):
    def test_baseline_judge_reuse_requires_matching_request_and_terminal_receipt(self):
        slot = "a" * 64
        request_hash = json_sha256(["model", "instructions", {"input": "same"}])
        usage = {"total_tokens": 1}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            start = root / f"judge-{slot}-start.json"
            receipt = root / f"judge-{slot}-receipt.json"
            args = (root, root, slot, [slot], "model")
            write(start, {"kind": "judge", "run_id": slot, "slot_id": slot, "input_sha256": request_hash})
            with self.assertRaisesRegex(ValueError, "ARCHIVED_JUDGE_OUTCOME_UNCONFIRMED"):
                judge_receipt(*args, request_hash)
            write(receipt, {"slot_id": slot, "input_sha256": request_hash, "worker_terminated": True,
                            "request_state": "processed", "usage": usage,
                            "value": {"output": {"model": "model", "payload": {}, "usage": usage}}})
            self.assertIsNone(judge_receipt(*args, json_sha256(["different"])))
            output, ref = judge_receipt(*args, request_hash)
            self.assertEqual(output.usage, usage)
            self.assertEqual(ref["sha256"], sha256(receipt.read_bytes()))

    def test_priority_holds_on_a_disagreement_even_when_both_aggregate_votes_pass(self):
        sessions = [{"cases": [{"test_id": "example", "attempts": [
            {"verdict": "PASS", "semantic": {"judge_status": "COMPLETED"},
             "checks": [{"check_id": "advisory", "engine": "semantic", "status": state}]}
        ]}]} for state in ("PASS", "FAIL")]
        outcome = priority_outcome(sessions, ["example"])
        self.assertEqual(outcome["state"], "HELD")
        self.assertEqual(outcome["disagreements"][0]["votes"], ["PASS", "FAIL"])
        self.assertEqual(priority_outcome([sessions[0], sessions[0]], ["example"])["state"], "PASS")

    def test_dedicated_rpc_cannot_be_replaced_with_preflight(self):
        case = {"case_id": "WINDOWS-MXC-POWERSHELL-READ", "actor": "qa_runner/codex_app_server",
                "sandbox": "readOnly", "network_access": False, "fixture": "powershell-case.txt",
                "required_exit_code": 0}
        digest = "a" * 64
        run_id = "b" * 32
        origin = {"run_id": run_id, "plan_sha256": digest, "actor": case["actor"], "rpc_id": 40}
        marker = f"PLUGIN_QA_CASE_{run_id}"
        executable = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        policy = {"type": "readOnly", "networkAccess": False}
        command = [executable, "-NoProfile", "-NonInteractive", "-Command",
                   "Get-Content -LiteralPath 'powershell-case.txt'"]
        records = {
            "start": origin,
            "rpc-request": {**origin, "request": {"id": 40, "method": "command/exec", "params": {
                "command": command, "cwd": r"C:\isolated\workspace", "timeoutMs": 3000, "sandboxPolicy": policy}}},
            "rpc-response": {**origin, "reply_id": 40, "exit_code": 0, "rpc_error_code": None, "marker": marker,
                             "fixture_sha256": sha256((marker + "\n").encode()), "status": "PASS"},
            "result": {**origin, "status": "PASS", "runtime_model_calls": 0, "checks": {
                "sandbox_engine": {"status": "PASS"},
                "windows_profile": {"status": "PASS", "requested": "mxc", "cli_argument": "mxc", "config_read": "mxc",
                                    "sandbox_mode": "read-only", "approval_policy_read": "never",
                                    "cli_version": "0.177.1", "probe_command": ["codex", "app-server"]},
                "powershell_read": {"command": [executable], "rpc_id": 22},
                "write_denial": {"unchanged": True, "exit_code": 1, "sandbox_policy": policy},
                "network_denial": {"exit_code": 13, "sandbox_policy": policy}}}
        }
        self.assertEqual(verify_powershell_read(records, case, digest, "0.177.1")["status"], "PASS")
        missing = dict(records)
        del missing["rpc-response"]
        with self.assertRaises((KeyError, ContractError)):
            verify_powershell_read(missing, case, digest, "0.177.1")
        mixed = deepcopy(records)
        mixed["rpc-request"]["request"]["params"]["command"][-1] = "Get-Content -LiteralPath 'preflight.txt'"
        with self.assertRaisesRegex(ContractError, "Dedicated PowerShell"):
            verify_powershell_read(mixed, case, digest, "0.177.1")
        with self.assertRaises(ContractError):
            verify_powershell_read(records, case, "c" * 64, "0.177.1")

    def test_import_rejects_wrong_response_and_rubric_before_reading_receipt(self):
        contract = ExecutionContract.__new__(ExecutionContract)
        contract.version = 2
        contract.reuse = {"side": "round-1-candidate", "case_id": "example", "run_id": "a" * 32,
                          "rubric_sha256": "b" * 64, "response_sha256": sha256(b"preserved")}
        case = {"test_id": "example", "rubric_sha256": "b" * 64}
        with patch("runners.execution_contract.read_bound") as read:
            for run_id, response, rubric in (("c" * 32, "preserved", "b" * 64),
                                             ("a" * 32, "different", "b" * 64),
                                             ("a" * 32, "preserved", "d" * 64)):
                with self.subTest(run_id=run_id, response=response, rubric=rubric):
                    with self.assertRaises(ContractError):
                        contract.vote("round-1-candidate", {**case, "rubric_sha256": rubric}, run_id,
                                      1, "model", "instructions", {"untrusted_data": {"plugin_response": response}})
            read.assert_not_called()

    def test_unconfirmed_judge_cannot_launch_again(self):
        with TemporaryDirectory() as directory, patch("runners.schedule.launch_judge") as launch:
            job = SimpleNamespace(directory=Path(directory), receipt=Mock())
            slot = "a" * 64
            (job.directory / f"judge-{slot}-start.json").touch()
            for receipt in (None, {"request_state": "unknown",
                                   "input_sha256": json_sha256(["model", "instructions", {}])}):
                job.receipt.return_value = receipt
                with self.assertRaises(Exhausted) as error:
                    scheduled_judge(job, "model", slot, "instructions", {}, retry_limit=2, retry_rejected=True)
                self.assertEqual(error.exception.stage, "request_outcome_unconfirmed")
            launch.assert_not_called()
