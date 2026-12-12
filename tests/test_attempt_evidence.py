"""Run STEP 6.4 through subprocess, filesystem and loopback fixtures only."""

from dataclasses import replace
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from runtime_fixture import app_server, send_fixture_telemetry


VERSION = "0.0.0-step64-fixture"
RESPONSE = "Controlled local fixture response"


def cli_fixture(mode, args):
    if args == ["--version"]:
        print(f"codex-cli {VERSION}")
        return 0
    if args[0] == "app-server":
        return app_server()
    sys.stdin.buffer.read()
    print("Controlled local fixture reached exec", file=sys.stderr, flush=True)
    print(json.dumps({"type": "thread.started", "thread_id": "local-fixture", "fixture_pid": os.getpid()}), flush=True)
    if mode in {"wait", "hard-wait"}:
        time.sleep(5 if mode == "hard-wait" else 12)
        if mode == "hard-wait":
            Path("fixture-worker-finished").touch()
        return 3
    if mode != "no-injection":
        skill, = Path(".agents/skills").iterdir()
        tags = {"skill": skill.name, "status": "ok", "invoke_type": "explicit", "model_slug": "local-fixture"}
        point = {"asInt": "1", "attributes": [{"key": key, "value": {"stringValue": value}}
                                             for key, value in tags.items()]}
        payload = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [
            {"name": "codex.skill.injected", "sum": {"dataPoints": [point]}},
        ]}]}]}
        send_fixture_telemetry(args, payload)
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": RESPONSE}}))
    completed = {"type": "turn.completed"}
    if mode in ("metered", "metered-wait"):
        completed["usage"] = {"input_tokens": 7, "cached_input_tokens": 2, "output_tokens": 3}
    print(json.dumps(completed), flush=True)
    if mode == "metered-wait":
        time.sleep(12)
    Path(args[args.index("--output-last-message") + 1]).write_text(RESPONSE, encoding="utf-8")
    if mode == "partial":
        sys.stdout.write('{"type":')
    return 0


if __name__ == "__main__" and sys.argv[1:2] == ["--fixture"]:
    raise SystemExit(cli_fixture(sys.argv[2], sys.argv[3:]))


import run_qa
from fixture_failure_evidence import preserve_failure
from runners import batch, codex_runner as runner
from runners.historical import EvidenceRef
from runners.telemetry import collect


class FixtureTelemetryTests(unittest.TestCase):
    def test_lost_acknowledgments_do_not_discard_observed_metrics(self):
        class LostAcknowledgment(HTTPConnection):
            def getresponse(self):
                with super().getresponse() as response:
                    response.read()
                raise ConnectionResetError("Controlled loss of the HTTP acknowledgment")

        payload = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [
            {"name": "codex.skill.injected", "sum": {"dataPoints": [{"asInt": "1", "attributes": [
                {"key": "skill", "value": {"stringValue": "fixture"}},
            ]}]}},
        ]}]}]}
        with collect() as (flags, rows), patch("runtime_fixture.HTTPConnection", LostAcknowledgment):
            send_fixture_telemetry(flags, payload)
        self.assertEqual([(row["name"], row["skill"]) for row in rows],
                         [("codex.skill.injected", "fixture")] * 3)


class AttemptEvidenceTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qa-step64-")))
        destination = os.environ.get("PLUGIN_QA_STEP64_TEST_ARTIFACTS")
        labels = {
            "test_profile_and_required_evidence": "normal",
            "test_cli_zero_without_injection_is_inconclusive": "no-injection",
            "test_partial_jsonl_preserves_raw_stream_and_valid_events": "partial",
            "test_storage_error_keeps_other_artifacts_and_run_id": "storage",
            "test_index_publish_error_keeps_run_and_integrity_evidence": "index-error",
            "test_timeout_retry_requires_confirmed_exit_and_preserves_first_attempt": "retry",
            "test_unconfirmed_exit_blocks_retry_other_cases_and_later_batch": "unconfirmed",
            "test_interruption_retains_process_exit_and_streams": "interrupt",
            "test_hard_stop_keeps_pending_attempt_and_blocks_a_new_batch": "hard-stop",
        }
        root = Path(destination).resolve() / labels[self._testMethodName] if destination else scratch / "artifacts"
        self.request = replace(run_qa.prepare("prompt-coach"), artifact_root=root,
                               verified_version=VERSION, response_contains=(RESPONSE,), timeout_seconds=4)
        self.enterContext(patch.dict(os.environ, {"CODEX_API_KEY": "local-step64-fixture-placeholder",
                                                  "PLUGIN_QA_CAPTURE_TELEMETRY": "1"}))
        self.enterContext(patch.object(runner, "windows_has_user_skills", return_value=False))
        self.enterContext(patch.object(runner, "windows_codex_home", return_value=scratch / "local-fixture-home"))

    def execute(self, mode, requests=None):
        cli = [sys.executable, str(Path(__file__).resolve()), "--fixture", mode]
        with patch.object(runner, "resolve_executable", return_value=cli):
            return batch.run_batch(requests or [self.request])[0]

    def read(self, attempt, kind):
        return json.loads(Path(attempt["artifact_paths"][kind]).read_bytes())

    def attempts(self, report):
        return report["cases"][0]["attempts"]

    def test_profile_and_required_evidence(self):
        report = self.execute("complete")
        self.assertEqual(report["exit_code"], 0)
        attempt, = self.attempts(report)
        index = self.read(attempt, "evidence_index")
        profile = self.read(attempt, "profile")
        self.assertEqual(report["preflight"]["skill_discovery"]["status"], "PASS")
        self.assertEqual(profile["run_id"], index["run_id"])
        self.assertEqual(profile["settings"]["cli_version_required"], VERSION)
        self.assertEqual(index["skill_discovery"]["status"], "PASS")
        self.assertEqual(index["skill_injection"]["status"], "PASS")
        self.assertEqual(index["collection_status"], "PASS")
        self.assertEqual(index["integrity"]["execution_integrity"], "PASS")
        for kind, record in index["refs"].items():
            with self.subTest(kind=kind):
                status = record.pop("verification_status")
                self.assertEqual(status, "PASS")
                self.assertIsInstance(EvidenceRef(**record).resolve(self.request.artifact_root), bytes)
        self.assertEqual(index["result"]["exit_code"], 0)

    def test_cli_zero_without_injection_is_inconclusive(self):
        report = self.execute("no-injection")
        attempt, = self.attempts(report)
        index = self.read(attempt, "evidence_index")
        self.assertEqual((report["exit_code"], report["counts"]["PASS"]), (1, 0))
        self.assertEqual((attempt["exit_code"], attempt["verdict"]), (0, "INCONCLUSIVE"))
        self.assertEqual(index["refs"]["telemetry"]["collection_status"], "missing")
        self.assertEqual(index["skill_injection"]["status"], "NOT_OBSERVABLE")
        self.assertEqual(index["final_response"]["status"], "PASS")

    def test_partial_jsonl_preserves_raw_stream_and_valid_events(self):
        report = self.execute("partial")
        attempt, = self.attempts(report)
        index = self.read(attempt, "evidence_index")
        self.assertEqual((report["exit_code"], attempt["exit_code"], attempt["verdict"]), (2, 0, "ERROR"))
        self.assertEqual(index["trace_errors"], [4])
        self.assertEqual(index["refs"]["events"]["collection_status"], "partial")
        self.assertTrue(Path(attempt["artifact_paths"]["stdout"]).read_bytes().endswith(b'{"type":'))
        self.assertEqual(len(Path(attempt["artifact_paths"]["events"]).read_bytes().splitlines()), 3)

    def test_storage_error_keeps_other_artifacts_and_run_id(self):
        save = runner.save_artifact

        def deny_response(path, data, key):
            if path.name == "response.md":
                save(path, data[:5], key)
                raise OSError("Controlled partial storage write")
            return save(path, data, key)

        with patch.object(runner, "save_artifact", side_effect=deny_response):
            report = self.execute("complete")
        attempt, = self.attempts(report)
        index = self.read(attempt, "evidence_index")
        self.assertEqual((report["exit_code"], attempt["exit_code"], attempt["verdict"]), (2, 0, "ERROR"))
        self.assertEqual(index["run_id"], attempt["run_id"])
        self.assertEqual(index["refs"]["response"]["collection_status"], "partial")
        for kind in ("stdout", "stderr", "events", "telemetry", "integrity_end"):
            self.assertEqual(index["refs"][kind]["collection_status"], "present")

    def test_index_publish_error_keeps_run_and_integrity_evidence(self):
        publish = runner.publish_run_json

        def deny_index(path, value, key):
            if path.name == "evidence-index.json":
                raise OSError("Controlled index publication failure")
            return publish(path, value, key)

        with patch.object(runner, "publish_run_json", side_effect=deny_index):
            report = self.execute("complete")
        attempt, = self.attempts(report)
        self.assertEqual((report["exit_code"], attempt["exit_code"], attempt["verdict"]), (2, 0, "ERROR"))
        self.assertEqual(self.read(attempt, "integrity")["run_id"], attempt["run_id"])
        self.assertEqual(self.read(attempt, "evidence_start")["run_id"], attempt["run_id"])
        self.assertNotIn("evidence_index", attempt["artifact_paths"])

    def test_timeout_retry_requires_confirmed_exit_and_preserves_first_attempt(self):
        launch = runner.launch
        earlier = {}
        calls = 0

        def retry(command, *args):
            nonlocal calls
            calls += 1
            if calls == 2:
                root = self.request.artifact_root
                earlier.update({p: p.read_bytes() for pattern in ("traces/*/*", "metadata/*/evidence-index.json",
                                                                 "metadata/*/integrity-process-exit.json")
                                for p in root.glob(pattern)})
                command = [*command[:3], "complete", *command[4:]]
            return launch(command, *args)

        with patch.object(runner, "launch", side_effect=retry):
            report = self.execute("wait", [replace(self.request, timeout_seconds=2,
                                                   max_attempts=2, retry_on=("timeout",))])
        first, second = self.attempts(report)
        self.assertEqual((first["execution_status"], first["verdict"], first["termination_confirmed"]),
                         ("timeout", "BLOCKED", True))
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual((second["first_run_id"], second["previous_run_id"]), (first["run_id"], first["run_id"]))
        second_index = self.read(second, "evidence_index")
        self.assertEqual(second_index["previous_run_id"], first["run_id"])
        self.assertEqual(second["verdict"], "PASS")
        self.assertEqual(report["exit_code"], 0)
        self.assertTrue(earlier)
        for path, data in earlier.items():
            self.assertEqual(path.read_bytes(), data)

    def test_unconfirmed_exit_blocks_retry_other_cases_and_later_batch(self):
        exit_check = runner.WindowsProcessJob if os.name == "nt" else runner
        method = "quiescent" if os.name == "nt" else "group_quiescent"
        with patch.object(exit_check, method, return_value=False):
            report = self.execute("wait", [replace(self.request, timeout_seconds=2,
                                                   max_attempts=2, retry_on=("timeout",)),
                                           replace(self.request, test_id="otherwise-runnable")])
        attempt, = self.attempts(report)
        self.assertEqual((attempt["execution_status"], attempt["termination_confirmed"]), ("timeout", False))
        self.assertEqual(report["cases"][1]["attempts"][0]["reason"], ["process_quiescence"])
        with patch.object(runner, "launch") as launch:
            later = self.execute("complete")
            launch.assert_not_called()
        self.assertEqual(later["exit_code"], 1)
        self.assertIn(attempt["run_id"], later["preflight"]["process_quiescence"]["detail"])

    def test_interruption_retains_process_exit_and_streams(self):
        spawn = subprocess.Popen

        class InterruptOnce(spawn):
            def __init__(self, command, *args, **kwargs):
                self.interrupt_at = Path(kwargs["stdout"].name) if "exec" in command else None
                super().__init__(command, *args, **kwargs)

            def wait(self, timeout=None):
                if self.interrupt_at:
                    path, self.interrupt_at = self.interrupt_at, None
                    deadline = time.monotonic() + 3
                    while not path.stat().st_size:
                        if time.monotonic() > deadline:
                            raise RuntimeError("Local child did not reach its stdout marker")
                        time.sleep(0.025)
                    raise KeyboardInterrupt
                return super().wait(timeout)

        with patch.object(runner.subprocess, "Popen", InterruptOnce):
            report = self.execute("wait")
        attempt, = self.attempts(report)
        index = self.read(attempt, "evidence_index")
        self.assertEqual((report["exit_code"], attempt["execution_status"]), (130, "interrupted"))
        self.assertTrue(attempt["termination_confirmed"])
        self.assertEqual(index["refs"]["stderr"]["collection_status"], "partial")
        self.assertEqual(index["refs"]["integrity_process-exit"]["collection_status"], "present")

    def test_hard_stop_keeps_pending_attempt_and_blocks_a_new_batch(self):
        with preserve_failure(run_qa.ROOT / "artifacts/metadata/local-test-failures", self.id(),
                              self.request.artifact_root.parent):
            scratch = tempfile.TemporaryDirectory(prefix="qa-step64-stop-")
            try:
                self.check_hard_stop(scratch.name)
            finally:
                # Windows may signal process exit before all inherited file handles
                # become deletable. Keep genuine cleanup failures visible.
                deadline = time.monotonic() + 5
                while True:
                    try:
                        scratch.cleanup()
                        break
                    except PermissionError as error:
                        if getattr(error, "winerror", None) not in (32, 33) or time.monotonic() >= deadline:
                            raise
                        time.sleep(0.05)

    def check_hard_stop(self, scratch):
        script = """
from dataclasses import replace
from pathlib import Path
import sys
from unittest.mock import patch
import run_qa
from runners import codex_runner as runner

root, fixture, version, scratch = sys.argv[1:]
request = replace(run_qa.prepare("prompt-coach"), artifact_root=Path(root),
                  verified_version=version, timeout_seconds=20)
with (patch.object(runner, "windows_has_user_skills", return_value=False),
      patch.object(runner, "windows_codex_home", return_value=Path(scratch)),
      patch.object(runner.tempfile, "gettempdir", return_value=scratch),
      patch.object(runner, "resolve_executable",
                   return_value=[sys.executable, fixture, "--fixture", "hard-wait"])):
    runner.run(request)
"""
        root = self.request.artifact_root
        workspace = None
        with subprocess.Popen([sys.executable, "-B", "-c", script, str(root),
                               str(Path(__file__).resolve()), VERSION, scratch], cwd=run_qa.ROOT) as supervisor:
            try:
                deadline = time.monotonic() + 8
                while True:
                    self.assertIsNone(supervisor.poll())
                    self.assertLess(time.monotonic(), deadline)
                    reservation = next(root.glob("metadata/*/launch-reservation.json"), None)
                    if reservation:
                        staged = json.loads(reservation.with_name("integrity-staged.json").read_bytes())
                        workspace = Path(staged["workspace_path"])
                        raw_fixture = workspace.parent / "stdout.log"
                        if raw_fixture.is_file() and raw_fixture.stat().st_size:
                            if os.name == "nt":
                                import _winapi
                                worker_pid = json.loads(raw_fixture.read_bytes())["fixture_pid"]
                                worker_handle = _winapi.OpenProcess(0x00100000, False, worker_pid)
                                self.addCleanup(_winapi.CloseHandle, worker_handle)
                            break
                    time.sleep(0.025)
            finally:
                if supervisor.poll() is None:
                    supervisor.kill()
                supervisor.wait(timeout=5)
        directory = reservation.parent
        pending = directory / "evidence-start.json"
        preserved = {path: path.read_bytes() for path in (reservation, pending, directory / "integrity-start.json")}
        self.assertNotEqual(supervisor.returncode, 0)
        self.assertEqual(json.loads(preserved[pending])["result"]["execution_status"], "pending")
        self.assertFalse((directory / "integrity-process-exit.json").exists())
        self.assertFalse((directory / "evidence-index.json").exists())
        later = self.execute("complete")
        self.assertEqual(later["exit_code"], 1)
        self.assertIn(directory.name, later["preflight"]["process_quiescence"]["detail"])
        self.assertEqual({path: path.read_bytes() for path in preserved}, preserved)
        if os.name == "nt":
            self.assertEqual(_winapi.WaitForSingleObject(worker_handle, 8000), _winapi.WAIT_OBJECT_0)
        deadline = time.monotonic() + 8
        while not (workspace / "fixture-worker-finished").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        (directory / "fixture-observer.json").write_text(json.dumps({
            "supervisor_exit_code": supervisor.returncode, "worker_reached_completion_marker": True,
            "later_batch_exit_code": later["exit_code"],
        }), encoding="utf-8")
