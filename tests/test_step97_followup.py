from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

from runners import windows_case
from runners.journal import read
from runners.section_evidence import section_labels


class SectionEvidenceTests(unittest.TestCase):
    def test_layout_checks_actual_labels_order_and_byte_ranges(self):
        raw = "## 1. 평가\r\n```\n## ignored\n```\n**개선:**\n## 3. 효과\n".encode("utf-8")
        records = section_labels(raw, ["평가", "개선", "효과"])
        self.assertEqual([title for title, _ in records], ["평가", "개선", "효과"])
        self.assertEqual([raw[start:end].decode("utf-8") for _, (start, end) in records],
                         ["## 1. 평가", "**개선:**", "## 3. 효과"])
        wrong = raw.replace(b"## 3.", b"## Unexpected\n## 3.")
        self.assertEqual([title for title, _ in section_labels(wrong, ["평가", "개선", "효과"])],
                         ["평가", "개선", "Unexpected", "효과"])


@dataclass
class Request:
    windows_profile: str = "mxc"
    sandbox_mode: str = "read-only"


class WindowsCaseTests(unittest.TestCase):
    def test_case_requires_its_own_successful_rpc_under_readonly_policy(self):
        def inspect(request, directory, needed_env, prepare_workspace, verified_action):
            prepare_workspace(directory)
            verified_action(None, None, monotonic() + 5, directory, "powershell.exe")
            return {"sandbox_engine": {"status": "PASS"}}

        def rpc(process, lines, deadline, method, params, request_id):
            self.assertEqual(method, "command/exec")
            self.assertEqual(params["sandboxPolicy"], {"type": "readOnly", "networkAccess": False})
            self.assertEqual(params["command"][-1], "Get-Content -LiteralPath 'powershell-case.txt'")
            marker = (Path(params["cwd"]) / "powershell-case.txt").read_text(encoding="ascii")
            if "wrong" in params["cwd"]:
                marker = "preflight marker"
            return {"id": request_id, "result": {"exitCode": 0, "stdout": marker}}

        with TemporaryDirectory() as directory, patch.object(windows_case.preflight, "inspect", side_effect=inspect), \
                patch.object(windows_case.preflight, "rpc", side_effect=rpc):
            for name, expected in (("right", "PASS"), ("wrong", "FAIL")):
                run = Path(directory) / name
                self.assertEqual(windows_case.powershell_read(Request(), run, "plan")["status"], expected)
                self.assertEqual(read(run / "rpc-response.json")["reply_id"],
                                 read(run / "rpc-request.json")["request"]["id"])

    def test_preflight_success_without_case_rpc_cannot_pass(self):
        with TemporaryDirectory() as directory, patch.object(
            windows_case.preflight, "inspect", return_value={"sandbox_engine": {"status": "PASS"}}
        ):
            result = windows_case.powershell_read(Request(), Path(directory) / "run", "plan")
            self.assertEqual(result["status"], "BLOCKED")
