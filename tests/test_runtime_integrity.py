"""Exercise the real launcher and cleanup with a controlled local Python process."""

from dataclasses import replace
import hashlib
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

WORKSPACE_SKILL = ".agents/skills/prompt-coach/SKILL.md"
FIXTURE_VERSION = "0.0.0-integrity-test"


def child(mode):
    if mode == "--version":
        print(f"codex-cli {FIXTURE_VERSION}")
        return 0
    stdin = sys.stdin.buffer.read()
    skill = Path(WORKSPACE_SKILL)
    print(json.dumps({"fixture_pid": os.getpid(), "mode": mode, "stdin_sha256": hashlib.sha256(stdin).hexdigest(),
                      "skill_sha256": hashlib.sha256(skill.read_bytes()).hexdigest()}), flush=True)
    print("Local process fixture reached its selected exit path", file=sys.stderr, flush=True)
    if mode == "timeout":
        time.sleep(45)
    elif mode == "changed":
        skill.write_bytes(b"Controlled modification of a disposable test copy")
        Path("unauthorized.txt").write_bytes(b"Controlled extra file")
    return 7 if mode == "nonzero" else 0


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--child":
    raise SystemExit(child(sys.argv[2]))

import run_qa
from runners import batch, codex_runner as runner
from runners.integrity import json_sha256, sha256


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qa-integrity-test-")))
        destination = os.environ.get("PLUGIN_QA_INTEGRITY_TEST_ARTIFACTS")
        self.base = replace(run_qa.prepare("prompt-coach"),
                            artifact_root=Path(destination).resolve() if destination else directory / "artifacts",
                            verified_version=FIXTURE_VERSION, timeout_seconds=3)
        # Local child exercises subprocess and filesystem behavior without accessing an account.
        self.enterContext(patch.dict(os.environ, {"CODEX_API_KEY": "local-integrity-fixture-placeholder",
                                                  "PLUGIN_QA_CAPTURE_TELEMETRY": "0"}))
        self.enterContext(patch.object(runner, "windows_has_user_skills", return_value=False))
        self.enterContext(patch.object(runner, "windows_codex_home", return_value=directory))
        self.enterContext(patch.object(runner, "resolve_executable",
                                      return_value=[sys.executable, str(Path(__file__).resolve()), "--child"]))
        self.directory = directory

    def execute(self, mode, request=None):
        request = request or self.base
        with patch.object(runner, "build_command",
                          side_effect=lambda cli, *_: [*cli, mode]):
            result = runner.run(request)
        record = json.loads(result.metadata_path.read_bytes())
        if os.environ.get("PLUGIN_QA_INTEGRITY_TEST_ARTIFACTS"):
            print(f"{mode} {result.run_id} {record['execution_status']} {record['exit_code']}", flush=True)
        return record

    def test_process_exit_paths_preserve_all_available_integrity_evidence(self):
        for mode, status, code in (("normal", "exited_zero", 0), ("nonzero", "unclassified_error", 7),
                                   ("timeout", "timeout", None)):
            with self.subTest(mode=mode):
                record = self.execute(mode)
                self.assertEqual(record["execution_status"], status)
                if code is None:
                    self.assertNotEqual(record["exit_code"], 0)
                    self.assertIsNotNone(record["exit_code"])
                    self.assertIn(record["termination"], ("job_termination_requested", "tree_termination_requested"))
                else:
                    self.assertEqual(record["exit_code"], code)
                    self.assertIsNone(record["termination"])
                self.assertNotEqual(record["qa_evaluation"]["verdict"], "PASS")
                self.assertEqual(record["runtime_qa"], "FAIL" if mode == "nonzero" else "BLOCKED")
                self.assertEqual(record["runtime_cleanup"], "removed")
                self.assertFalse(Path(record["runtime_workspace"]).exists())
                payload = json.loads(Path(record["artifact_paths"]["stdout"]).read_bytes())
                self.assertEqual(payload["mode"], mode)
                self.assertGreater(payload["fixture_pid"], 0)
                integrity = record["integrity"]
                for name in ("original_integrity", "execution_integrity", "evidence_completeness"):
                    self.assertEqual(integrity[name], "PASS", integrity["evidence_gaps"])
                self.assertEqual(integrity["before"], integrity["after"])
                self.assertEqual(integrity["staged"], integrity["pre_cleanup"])
                self.assertEqual(payload["stdin_sha256"], integrity["case"]["stdin_sha256"])
                self.assertEqual(payload["skill_sha256"], integrity["staged"]["files"][WORKSPACE_SKILL][1])
                prepared = self.base.prepared_inputs
                case = run_qa.load_cases(prepared.dataset_path)[0]
                self.assertEqual(integrity["case"]["input_sha256"], sha256(case["input"].encode()))
                self.assertEqual(integrity["case"]["expected_sha256"], json_sha256(case["expected"]))
                self.assertEqual(integrity["before"]["metadata"]["sha256"], sha256(prepared.metadata_path.read_bytes()))
                paths = {key: Path(value) for key, value in integrity["checkpoints"].items()}
                self.assertEqual(set(paths), {"start", "before", "staged", "pre-launch", "process-exit",
                                             "pre-cleanup", "end"})
                self.assertEqual(json.loads(paths["pre-cleanup"].read_bytes())["workspace"], integrity["pre_cleanup"])
                self.assertEqual(json.loads(paths["process-exit"].read_bytes())["exit_code"], record["exit_code"])

    def test_pre_cleanup_detects_disposable_workspace_changes(self):
        record = self.execute("changed")
        integrity = record["integrity"]
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(integrity["original_integrity"], "PASS")
        self.assertEqual(integrity["execution_integrity"], "FAIL")
        self.assertEqual(integrity["evidence_completeness"], "PASS")
        self.assertEqual(integrity["pre_cleanup"]["differences"]["changed"], [WORKSPACE_SKILL])
        self.assertEqual(integrity["pre_cleanup"]["differences"]["added"], ["unauthorized.txt"])
        self.assertFalse(Path(record["runtime_workspace"]).exists())

    def test_prepared_dataset_change_blocks_launch(self):
        prepared = self.base.prepared_inputs
        copy = self.directory / "dataset.jsonl"
        shutil.copyfile(prepared.dataset_path, copy)
        with copy.open("ab") as file:
            file.write(b"\n")
        record = self.execute("dataset-changed", replace(self.base, prepared_inputs=replace(
            prepared, dataset_path=copy,
        )))
        self.assertFalse(record["launch_attempted"])
        self.assertEqual(record["execution_status"], "integrity_failed")
        self.assertEqual(record["integrity"]["original_integrity"], "PASS")
        self.assertEqual(record["integrity"]["execution_integrity"], "FAIL")
        self.assertEqual(record["integrity"]["evidence_completeness"], "BLOCKED")

    def test_missing_checkpoint_blocks_launch_and_preserves_exit_record(self):
        publish = runner.publish_run_json

        def denied(path, value, key):
            if path.name == "integrity-staged.json":
                raise PermissionError("controlled write denial")
            return publish(path, value, key)

        with patch.object(runner, "publish_run_json", side_effect=denied):
            record = self.execute("checkpoint-denied")
        self.assertFalse(record["launch_attempted"])
        self.assertEqual(record["integrity"]["execution_integrity"], "BLOCKED")
        self.assertEqual(record["integrity"]["evidence_completeness"], "BLOCKED")
        self.assertTrue(Path(record["artifact_paths"]["integrity"]).exists())

    def test_terminal_record_survives_run_metadata_write_failure(self):
        publish = runner.publish_run_json

        def denied(path, value, key):
            if path.name == "run_metadata.json":
                raise PermissionError("controlled write denial")
            return publish(path, value, key)

        with (patch.object(runner, "publish_run_json", side_effect=denied),
              patch.object(runner, "build_command", side_effect=lambda cli, *_: [*cli, "normal"])):
            result = runner.run(self.base)
        summary = batch.evidence(result)
        self.assertEqual(result.metadata_path.name, "integrity-end.json")
        self.assertEqual(summary["run_id"], result.run_id)
        self.assertTrue(summary["launch_attempted"])
        self.assertEqual(summary["execution_integrity"], "PASS")
        self.assertEqual(summary["evidence_completeness"], "BLOCKED")
        self.assertTrue(Path(summary["artifact_paths"]["stdout"]).exists())
        if os.environ.get("PLUGIN_QA_INTEGRITY_TEST_ARTIFACTS"):
            print(f"metadata-denied {result.run_id} {result.status}", flush=True)

    def test_structured_redaction_preserves_json_file_manifest(self):
        path = self.directory / "redaction.json"
        runner.publish_run_json(path, {"files": {"authorization": [0, sha256(b"")]},
                                      "error": "token placeholder-auth-secret"}, "placeholder-auth-secret")
        parsed = json.loads(path.read_bytes())
        self.assertIn("authorization", parsed["files"])
        self.assertEqual(parsed["error"], "token [REDACTED]")

    def test_hard_kill_leaves_durable_incomplete_run_marker(self):
        script = """
from dataclasses import replace
from pathlib import Path
import sys
import time
from unittest.mock import patch
import run_qa
from runners import codex_runner

request = replace(run_qa.prepare("prompt-coach"), artifact_root=Path(sys.argv[1]))
with patch.object(codex_runner, "resolve_executable", side_effect=lambda _name: time.sleep(30)):
    codex_runner.run(request)
"""
        root = self.base.artifact_root / "hard-stop"
        with subprocess.Popen([sys.executable, "-c", script, str(root)], cwd=run_qa.ROOT) as process:
            try:
                deadline = time.monotonic() + 10
                while not (records := list(root.glob("metadata/*/integrity-before.json"))):
                    self.assertIsNone(process.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
        directory = records[0].parent
        marker = json.loads((directory / "integrity-start.json").read_bytes())
        self.assertEqual(marker["pending"]["status"], "NOT_OBSERVABLE")
        self.assertFalse((directory / "integrity-end.json").exists())
        self.assertFalse((directory / "run_metadata.json").exists())
        self.assertNotEqual(process.returncode, 0)
        with (directory / "observer.json").open("x", encoding="utf-8") as file:
            json.dump({"pid": process.pid, "exit_code": process.returncode,
                       "action": "Test parent killed the QA runner after its before checkpoint"}, file)
        if os.environ.get("PLUGIN_QA_INTEGRITY_TEST_ARTIFACTS"):
            print(f"hard-stop {directory.name} {process.returncode}", flush=True)


if __name__ == "__main__":
    unittest.main()
