import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fixture_failure_evidence import preserve_failure


class FixtureFailureEvidenceTests(unittest.TestCase):
    def test_timeout_and_previous_process_are_saved_before_temporary_fixture_cleanup(self):
        secret = "fixture-secret-for-redaction"
        with TemporaryDirectory() as saved:
            with TemporaryDirectory() as scratch:
                root = Path(scratch)
                traces = root / "artifacts/traces"
                traces.mkdir(parents=True)
                (traces / "stderr.log").write_text(secret, encoding="utf-8")
                (traces / "auth.json").write_text(secret, encoding="utf-8")
                with patch.dict(os.environ, {"CODEX_API_KEY": secret}):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        with preserve_failure(Path(saved), self.id(), root) as evidence:
                            completed = evidence.run([sys.executable, "-c", "import sys; sys.exit(7)"],
                                                     capture_output=True, timeout=10)
                            self.assertEqual(completed.returncode, 7)
                            evidence.run([sys.executable, "-c", "import time; time.sleep(60)"],
                                         capture_output=True, timeout=0.3)
            report, = Path(saved).rglob("failure.json")
            summary = json.loads(report.read_bytes())
            completed, timeout = summary["subprocesses"]
            self.assertEqual((completed["exit_code"], completed["timeout"]), (7, False))
            self.assertEqual((timeout["exit_code"], timeout["timeout"]), (None, True))
            self.assertEqual(summary["exception_type"], "TimeoutExpired")
            self.assertEqual(summary["test_id"], self.id())
            self.assertIn("TimeoutExpired", (report.parent / summary["stack_trace"]).read_text(encoding="utf-8"))
            self.assertFalse((report.parent / "artifacts/traces/auth.json").exists())
            self.assertEqual((report.parent / "artifacts/traces/stderr.log").read_bytes(), b"[REDACTED]")
            for path in report.parent.rglob("*"):
                if path.is_file():
                    self.assertNotIn(secret.encode(), path.read_bytes())
