from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import run_qa
from runners import codex_runner as runner


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="plugin-qa-unit-")
        self.addCleanup(temp.cleanup)
        self.artifacts = Path(temp.name) / "artifacts"
        request = run_qa.prepare("prompt-coach")
        # Synthetic case and output stay inside the unit test's temporary directory.
        self.request = runner.RunRequest(
            **{**vars(request), "artifact_root": self.artifacts,
               "prompt": "$fixture\n\nSynthetic unit test", "test_id": "UNIT"}
        )
        self.executable = self.enterContext(patch.object(runner, "resolve_executable",
                                                         return_value=["codex-fixture"]))
        self.enterContext(patch.dict(os.environ, {"CODEX_API_KEY": "unit-test-secret"}))
        self.user_skills = self.enterContext(patch.object(runner, "windows_has_user_skills", return_value=False))
        self.codex_home = Path(temp.name) / "dedicated-codex"
        self.enterContext(patch.object(runner, "windows_codex_home", return_value=self.codex_home))
        self.probe = self.enterContext(patch.object(runner.subprocess, "run", return_value=
            subprocess.CompletedProcess([], 0, b"codex-cli 0.174.0\n", b"")))

    def read_metadata(self, result):
        return json.loads(result.metadata_path.read_text(encoding="utf-8"))

    def test_configuration_and_command(self):
        request = run_qa.prepare("prompt-coach")
        self.assertEqual(request.test_id, "PC-SMOKE-001")
        self.assertEqual(request.prompt, "$prompt-coach\n\nOracle SQL을 개선해줘.")
        workspace = Path("Path With Spaces")
        command = runner.build_command(["codex-fixture"], workspace, workspace / "response.txt", "read-only")
        self.assertIn(str(workspace), command)
        self.assertIn("--ephemeral", command)
        self.assertIn("--ignore-user-config", command)
        self.assertIn("project_root_markers=[]", command)
        self.assertIn("--json", command)
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
        self.assertIn('approval_policy="never"', command)
        self.assertIn('cli_auth_credentials_store="file"', command)
        self.assertEqual('windows.sandbox="elevated"' in command, os.name == "nt")
        self.assertNotIn('windows.sandbox="unelevated"', command)
        self.assertEqual(command[-1], "-")

    @patch.object(runner, "launch")
    def test_missing_executable(self, launch):
        self.executable.side_effect = FileNotFoundError
        result = runner.run(self.request)
        self.assertEqual(result.status, "executable_missing")
        self.assertIsNone(self.read_metadata(result)["exit_code"])
        launch.assert_not_called()

    @patch.object(runner, "launch")
    def test_missing_auth_and_unverified_version_do_not_launch(self, launch):
        with patch.dict(os.environ, {"CODEX_API_KEY": ""}):
            self.assertEqual(runner.run(self.request).status, "authentication_unavailable")
        self.probe.return_value.stdout = b"codex-cli 9.9.9\n"
        self.probe.return_value.stderr = b"version diagnostic unit-test-secret"
        result = runner.run(self.request)
        self.assertEqual(result.status, "unsupported_cli_version")
        paths = self.read_metadata(result)["artifact_paths"]
        self.assertEqual(Path(paths["version_stdout"]).read_bytes(), b"codex-cli 9.9.9\n")
        self.assertEqual(Path(paths["version_stderr"]).read_bytes(), b"version diagnostic [REDACTED]")
        launch.assert_not_called()

    @patch.object(runner, "launch")
    def test_version_timeout_preserves_partial_diagnostics(self, launch):
        self.probe.side_effect = subprocess.TimeoutExpired(
            "codex-fixture", 10, output=b"partial version", stderr=b"partial diagnostic"
        )
        result = runner.run(self.request)
        self.assertEqual(result.status, "version_probe_timeout")
        paths = self.read_metadata(result)["artifact_paths"]
        self.assertEqual(Path(paths["version_stdout"]).read_bytes(), b"partial version")
        self.assertEqual(Path(paths["version_stderr"]).read_bytes(), b"partial diagnostic")
        self.assertNotIn("events", paths)
        launch.assert_not_called()

    @patch.object(runner, "launch")
    def test_conflicting_windows_skills_prevent_launch(self, launch):
        self.user_skills.return_value = True
        self.assertEqual(runner.run(self.request).status, "isolation_unavailable")
        launch.assert_not_called()

    def test_evidence_output_is_preserved_and_redacted(self):
        def fixture(command, workspace, env, prompt, stdout, stderr, timeout):
            self.assertFalse(workspace.is_relative_to(self.request.project_root))
            self.assertFalse((workspace / "AGENTS.md").exists())
            self.assertTrue((workspace / ".agents/skills" / self.request.skill_name / "SKILL.md").is_file())
            self.assertEqual(env["CODEX_API_KEY"], "unit-test-secret")
            if os.name == "nt":
                self.assertEqual(env["CODEX_HOME"], str(self.codex_home))
                self.assertFalse(Path(env["CODEX_HOME"]).is_relative_to(workspace.parent))
            self.assertEqual(prompt, self.request.prompt)
            stdout.write_bytes(b'{"type":"thread.started","thread_id":"fixture"}\r\npartial')
            stderr.write_bytes(b"fixture unit-test-secret")
            Path(command[command.index("--output-last-message") + 1]).write_bytes(b"raw answer\n")
            return 0, None

        with patch.object(runner, "launch", side_effect=fixture):
            first = runner.run(self.request)
            second = runner.run(self.request)
        self.assertEqual(first.status, "exited_zero")
        self.assertNotEqual(first.run_id, second.run_id)
        data = self.read_metadata(first)
        self.assertEqual(first.verdict, "ERROR")
        self.assertEqual(data["qa_evaluation"]["checks"]["cli_execution"], "NOT_OBSERVABLE")
        self.assertEqual(data["qa_evaluation"]["trace_errors"], [2])
        self.assertEqual(data["skill_loading"], "NOT_OBSERVABLE")
        self.assertEqual(data["runtime_cleanup"], "removed")
        self.assertNotIn(self.request.prompt, json.dumps(data))
        self.assertNotIn("CODEX_API_KEY", self.probe.call_args.kwargs["env"])
        paths = {key: Path(value) for key, value in data["artifact_paths"].items()}
        self.assertFalse(Path(data["runtime_workspace"]).exists())
        self.assertEqual(paths["stdout"].read_bytes(), b'{"type":"thread.started","thread_id":"fixture"}\r\npartial')
        self.assertEqual(paths["events"].read_bytes(), b'{"type":"thread.started","thread_id":"fixture"}\r\n')
        self.assertEqual(paths["stderr"].read_bytes(), b"fixture [REDACTED]")
        self.assertEqual(paths["response"].read_bytes(), b"raw answer\n")
        with patch.object(runner.uuid, "uuid4", return_value=Mock(hex=first.run_id)):
            with self.assertRaises(FileExistsError):
                runner.run(self.request)
        self.assertEqual(self.read_metadata(first), data)

    def test_failure_categories_require_diagnostic_evidence(self):
        for diagnostic, expected in [
            (b'{"type":"error","message":"401 Unauthorized"}', "authentication_failed"),
            (b'{"type":"turn.failed","error":{"message":"429 Too Many Requests"}}', "usage_limited"),
            (b'{"type":"turn.failed","error":{"message":"HTTP 429"}}', "usage_limited"),
            (b'{"type":"item.completed","item":{"text":"401 Unauthorized"}}', "unclassified_error"),
            (b'invalid but ambiguous', "unclassified_error"),
        ]:
            with self.subTest(expected=expected):
                self.assertEqual(runner.execution_status(1, runner.extract_events(diagnostic), b""), expected)
        failure = runner.extract_events(b'{"type":"turn.failed","error":{"message":"invalid_api_key"}}')
        self.assertEqual(runner.execution_status(0, failure, b""), "authentication_failed")

    def test_timeout_preserves_partial_streams_without_inventing_response(self):
        def on_start(command, **kwargs):
            kwargs["stdout"].write(b'{"type":"thread.started"}\n{"type":')
            kwargs["stderr"].write(b"diagnostic")
            Path(command[command.index("--output-last-message") + 1]).touch()
            process = Mock(returncode=1)
            process.wait.side_effect = [subprocess.TimeoutExpired(command, 120), 1]
            return process

        with (patch.object(runner.subprocess, "Popen", side_effect=on_start) as popen,
              patch.object(runner, "WindowsProcessJob", side_effect=OSError("fixture job denial")),
              patch.object(runner, "stop_process_tree", return_value="tree_termination_requested") as stop):
            result = runner.run(self.request)
        self.assertEqual(result.status, "timeout")
        self.assertEqual(stop.call_count, 1)
        self.assertEqual(popen.call_args.args[0][-1], "-")
        data = self.read_metadata(result)
        self.assertEqual(data["exit_code"], 1)
        self.assertEqual(data["termination"], "tree_termination_requested")
        paths = {key: Path(value) for key, value in data["artifact_paths"].items()}
        self.assertNotIn("response", paths)
        self.assertTrue(paths["stdout"].read_bytes().endswith(b'{"type":'))
        self.assertEqual(paths["events"].read_bytes(), b'{"type":"thread.started"}\n')
        self.assertEqual(paths["stderr"].read_bytes(), b"diagnostic")

    @unittest.skipUnless(os.name == "nt", "Windows Job Object behavior")
    def test_windows_timeout_terminates_job_before_fallback(self):
        process = Mock(returncode=1)
        process.wait.side_effect = [subprocess.TimeoutExpired("codex-fixture", 1), 1]
        with (patch.object(runner.subprocess, "Popen", return_value=process),
              patch.object(runner, "WindowsProcessJob") as job,
              patch.object(runner, "stop_process_tree") as fallback):
            cwd = self.artifacts.parent
            result = runner.launch(["codex-fixture"], cwd, {}, "fixture", cwd / "out", cwd / "err", 1)
        self.assertEqual(result, (1, "job_termination_requested"))
        job.assert_called_once_with(process)
        job.return_value.close.assert_called_once()
        fallback.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows taskkill behavior")
    def test_windows_timeout_requests_tree_and_has_parent_fallback(self):
        process = Mock(pid=123)
        self.assertEqual(runner.stop_process_tree(process), "tree_termination_requested")
        self.assertEqual(self.probe.call_args.args[0][1:], ["/PID", "123", "/T", "/F"])
        process.kill.assert_not_called()
        self.probe.return_value.returncode = 1
        self.assertEqual(runner.stop_process_tree(process), "parent_termination_only")
        process.kill.assert_called_once()

    def test_launch_error_preserves_opened_streams(self):
        with patch.object(runner.subprocess, "Popen", side_effect=PermissionError("fixture denial")):
            result = runner.run(self.request)
        self.assertEqual(result.status, "runner_error")
        self.assertEqual(result.verdict, "ERROR")
        data = self.read_metadata(result)
        self.assertIn("fixture denial", data["error"])
        self.assertIn("stdout", data["artifact_paths"])
        self.assertIn("stderr", data["artifact_paths"])
        self.assertNotIn("events", data["artifact_paths"])
        self.assertNotIn("response", data["artifact_paths"])

    def test_cleanup_error_preserves_completed_run_evidence(self):
        temporary_runtime = runner.temporary_runtime

        @contextmanager
        def fail_after_cleanup(project_root):
            with temporary_runtime(project_root) as folder:
                yield folder
            raise runner.RuntimeCleanupError("fixture cleanup denial")

        def fixture(command, workspace, env, prompt, stdout, stderr, timeout):
            stdout.write_bytes(b'{"type":"turn.completed"}\n')
            stderr.touch()
            return 0, None

        with (patch.object(runner, "temporary_runtime", side_effect=fail_after_cleanup),
              patch.object(runner, "launch", side_effect=fixture)):
            result = runner.run(self.request)
        self.assertEqual(result.status, "cleanup_failed")
        data = self.read_metadata(result)
        self.assertEqual(data["exit_code"], 0)
        self.assertEqual(data["runtime_cleanup"], "failed")
        self.assertEqual(data["runtime_cleanup_error"], "fixture cleanup denial")
        self.assertEqual(Path(data["artifact_paths"]["events"]).read_bytes(), b'{"type":"turn.completed"}\n')


class WindowsCodexHomeTests(unittest.TestCase):
    def test_dedicated_home_is_separate_and_rejects_session_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            home = root / "qa-codex"
            project = root / "project"
            project.mkdir()
            (root / "scratch").mkdir()
            with (patch.dict(os.environ, {"PLUGIN_QA_WINDOWS_CODEX_HOME": str(home)}),
                  patch.object(runner.tempfile, "gettempdir", return_value=str(root / "scratch"))):
                self.assertEqual(runner.windows_codex_home(project, provision=True), home)
                with self.assertRaisesRegex(ValueError, "Provision"):
                    runner.windows_codex_home(project)
                setup = home / ".sandbox"
                setup.mkdir()
                (setup / "setup_marker.json").touch()
                self.assertEqual(runner.windows_codex_home(project), home)
                with runner.temporary_runtime(project) as workspace:
                    self.assertFalse(home.is_relative_to(workspace))
                self.assertFalse(workspace.exists())
                self.assertTrue(setup.exists())
                (home / "skills").mkdir()
                with self.assertRaisesRegex(ValueError, "Unexpected entry.*skills"):
                    runner.windows_codex_home(project)

    def test_dedicated_home_cannot_adopt_existing_or_project_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = root / "project"
            project.mkdir()
            existing = root / "existing"
            existing.mkdir()
            (existing / "auth.json").touch()
            with patch.object(runner.tempfile, "gettempdir", return_value=str(root / "scratch")):
                with patch.dict(os.environ, {"PLUGIN_QA_WINDOWS_CODEX_HOME": str(existing)}):
                    with self.assertRaisesRegex(ValueError, "Initialize an empty"):
                        runner.windows_codex_home(project, provision=True)
                with patch.dict(os.environ, {"PLUGIN_QA_WINDOWS_CODEX_HOME": str(project / "qa")}):
                    with self.assertRaisesRegex(ValueError, "must be separate"):
                        runner.windows_codex_home(project, provision=True)


if __name__ == "__main__":
    unittest.main()
