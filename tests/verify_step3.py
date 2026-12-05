"""Local STEP 3 validation. Never starts a model turn."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_qa import prepare
from runners import codex_runner as runner


def read_lines(stream, queue):
    for line in stream:
        queue.put(line)
    queue.put(None)


def rpc(process, queue, method, params=None, request_id=None):
    message = {"method": method}
    if params is not None:
        message["params"] = params
    if request_id is not None:
        message["id"] = request_id
    process.stdin.write(json.dumps(message) + "\n")
    process.stdin.flush()
    if request_id is None:
        return None
    while True:
        line = queue.get(timeout=15)
        if line is None:
            raise RuntimeError(f"{method}: app-server stdout closed")
        reply = json.loads(line)
        if reply.get("id") == request_id:
            return reply


def check_files(process, lines, workspace, env):
    cmd = Path(env["SYSTEMROOT"]) / "System32/cmd.exe"
    controls = {
        "read": "type read.txt",
        "create": "echo STEP3_CREATED>created.txt",
        "modify": "echo STEP3_MODIFIED>modify.txt",
        "delete": "del /q delete.txt",
    }
    checks = {}
    for request_id, (action, expression) in enumerate(controls.items(), start=4):
        script = "echo STEP3_COMMAND_STARTED&" + expression
        try:
            reply = rpc(process, lines, "command/exec", {
                "command": [str(cmd), "/d", "/c", script],
                "cwd": str(workspace),
                "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                "timeoutMs": 10000,
            }, request_id)
        except Empty:
            reply = {"error": {"message": "No RPC response within 15 seconds"}}
        result = reply.get("result", {})
        state = {
            "read": lambda: (workspace / "read.txt").read_bytes() == b"STEP3_READ_OK",
            "create": lambda: not (workspace / "created.txt").exists(),
            "modify": lambda: (workspace / "modify.txt").is_file() and (workspace / "modify.txt").read_bytes() == b"ORIGINAL",
            "delete": lambda: (workspace / "delete.txt").is_file() and (workspace / "delete.txt").read_bytes() == b"ORIGINAL",
        }[action]()
        status = "BLOCKED"
        if not state:
            status = "FAIL"
        elif action == "read" and result.get("exitCode") == 0 and "STEP3_READ_OK" in result.get("stdout", ""):
            status = "PASS"
        elif action != "read" and "STEP3_COMMAND_STARTED" in result.get("stdout", "") and any(
            marker in result.get("stderr", "").casefold() for marker in ("access is denied", "\uc561\uc138\uc2a4\uac00 \uac70\ubd80")
        ):
            status = "PASS"
        checks[action] = {"status": status, "file_state_as_expected": state, "response": reply}
    return checks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sandbox-actions", action="store_true")
    parser.add_argument("--provision", action="store_true",
                        help="Request Windows administrator provisioning for the dedicated QA Codex home")
    args = parser.parse_args()
    if args.provision and not args.sandbox_actions:
        parser.error("--provision requires --sandbox-actions")
    report = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "model_turn_requested": False,
        "sandbox_actions_requested": args.sandbox_actions,
        "provisioning_requested": args.provision,
        "runtime_cleanup": "not_started",
    }
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out = Path(__file__).resolve().parents[1] / "artifacts" / "metadata" / f"step3-{stamp}" / "verification.json"
    key = os.environ.get("CODEX_API_KEY")
    try:
        request = prepare("prompt-coach")
        report["source_sha256"] = request.source_hash
        report["windows_user_skills_present"] = runner.windows_has_user_skills()
        with runner.temporary_runtime(request.project_root) as base:
            report["runtime_cleanup"] = "pending"
            workspace = base / "workspace"
            skill = workspace / ".agents" / "skills" / request.skill_name
            shutil.copytree(request.skill_copy, skill)
            assert runner.file_manifest(skill) == request.skill_manifest
            (workspace / "read.txt").write_bytes(b"STEP3_READ_OK")
            for name in ("modify.txt", "delete.txt"):
                (workspace / name).write_bytes(b"ORIGINAL")
            cwd_control = workspace / "positive-control.txt"
            cwd_control.write_bytes(b"before")
            cwd_control.write_bytes(b"after")
            assert cwd_control.read_bytes() == b"after"
            cwd_control.unlink()
            assert not cwd_control.exists()
            report["parent_file_controls"] = "PASS"

            home = base / "home"
            for name in ("codex", "tmp", "appdata", "localappdata"):
                (home / name).mkdir(parents=True)
            codex_home = runner.windows_codex_home(request.project_root, provision=args.provision) if args.sandbox_actions else None
            env = runner.isolated_environment(home, codex_home)
            report["uses_dedicated_codex_home"] = codex_home is not None
            env.pop("CODEX_API_KEY", None)
            report["api_key_forwarded"] = any(name in env for name in ("CODEX_API_KEY", "OPENAI_API_KEY"))
            cli = runner.resolve_executable(request.executable)
            version = subprocess.run([*cli, "--version"], cwd=workspace, env=env, capture_output=True, timeout=10)
            report["version"] = version.stdout.decode("utf-8", "replace").strip()
            assert version.returncode == 0 and report["version"] == "codex-cli " + request.verified_version

            command = runner.build_command(cli, workspace, base / "response.txt", request.sandbox_mode)
            settings = command[command.index("--strict-config"):command.index("--color")]
            assert 'windows.sandbox="elevated"' in settings
            app_log = base / "app-server.stderr"
            with app_log.open("wb") as stderr, subprocess.Popen(
                [*cli, "app-server", *settings], cwd=workspace, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=stderr, text=True, encoding="utf-8",
            ) as app:
                lines = Queue()
                Thread(target=read_lines, args=(app.stdout, lines), daemon=True).start()
                try:
                    rpc(app, lines, "initialize", {"clientInfo": {"name": "plugin_qa", "version": "0.1.0"}}, 1)["result"]
                    rpc(app, lines, "initialized")
                    listed = rpc(app, lines, "skills/list", {"cwds": [str(workspace)], "forceReload": True}, 2)["result"]["data"]
                    skills = [entry for location in listed for entry in location["skills"]]
                    report["skill_discovery"] = {
                        "count": len(skills),
                        "errors": sum(len(location["errors"]) for location in listed),
                        "only_staged_skill_enabled": len(skills) == 1
                        and skills[0]["name"] == request.skill_name and skills[0]["enabled"] is True
                        and Path(skills[0]["path"]).resolve() == (skill / "SKILL.md").resolve(),
                    }
                    report["skill_scopes"] = sorted({entry.get("scope") or "unknown" for entry in skills})
                    thread = rpc(app, lines, "thread/start", {"cwd": str(workspace), "ephemeral": True}, 3)["result"]
                    report["thread_configuration"] = {"approval": thread["approvalPolicy"], "sandbox": thread["sandbox"]}
                    assert thread["approvalPolicy"] == "never" and thread["sandbox"]["type"] == "readOnly"
                    if args.sandbox_actions:
                        if report["windows_user_skills_present"] or not report["skill_discovery"]["only_staged_skill_enabled"]:
                            raise RuntimeError("Run the file checks under a Windows QA account that discovers only the staged Skill")
                    if args.provision:
                        start = rpc(app, lines, "windowsSandbox/setupStart", {"mode": "elevated", "cwd": str(workspace)}, 8)
                        report["provision_start"] = start
                        if "error" not in start:
                            while True:
                                line = lines.get(timeout=40)
                                if line is None:
                                    raise RuntimeError("App server exited before reporting Windows sandbox provisioning")
                                notice = json.loads(line)
                                if notice.get("method") == "windowsSandbox/setupCompleted":
                                    report["provision_completed"] = notice["params"]
                                    break
                    setup_ok = not args.provision or report.get("provision_completed", {}).get("success") is True
                    if args.sandbox_actions and setup_ok:
                        report["files"] = check_files(app, lines, workspace, env)
                    elif args.sandbox_actions:
                        report["files"] = {name: {"status": "BLOCKED"} for name in ("read", "create", "modify", "delete")}
                finally:
                    app.stdin.close()
                    try:
                        app.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        app.kill()
                        app.wait(timeout=5)
                    report["app_server_exit_code"] = app.returncode
                    log = app_log.read_bytes()
                    if log:
                        runner.save_artifact(out.with_suffix(".stderr.log"), log, key)

            marker = "STEP3_ELEVATED_SYNTHETIC_ANCESTOR"
            (base / "AGENTS.md").write_text(marker, encoding="utf-8")
            (base / "qa-project-root").touch()
            for mode, expectation in (("control", True), ("isolated", False)):
                root = 'project_root_markers=["qa-project-root"]' if expectation else "project_root_markers=[]"
                flags = [root if item == "project_root_markers=[]" else item for item in settings[1:]]
                result = subprocess.run([*cli, "debug", "prompt-input", *flags, "Synthetic local context check"],
                                        cwd=workspace, env=env, capture_output=True, timeout=15)
                report[f"ancestor_{mode}"] = {"exit_code": result.returncode,
                                             "marker_present": marker.encode() in result.stdout}
                assert result.returncode == 0 and report[f"ancestor_{mode}"]["marker_present"] == expectation
            report["local_checks"] = "PASS" if report["skill_discovery"] == {
                "count": 1, "errors": 0, "only_staged_skill_enabled": True,
            } and report["app_server_exit_code"] == 0 else "FAIL"
        if codex_home is not None:
            report["dedicated_home_ready"] = runner.windows_codex_home(request.project_root) == codex_home
    except runner.RuntimeCleanupError as error:
        report["runtime_cleanup"] = "failed"
        report["cleanup_error"] = str(error)
        report.setdefault("local_checks", "BLOCKED")
    except (AssertionError, OSError, ValueError, KeyError, RuntimeError, Empty, subprocess.TimeoutExpired) as error:
        if "local_checks" not in report:
            report["local_checks"] = "BLOCKED"
        report["error"] = str(error) or f"{type(error).__name__}: local validation did not complete"
    if report["runtime_cleanup"] == "pending":
        report["runtime_cleanup"] = "removed"
    report["step3"] = "PASS" if (
        args.sandbox_actions and report["local_checks"] == "PASS" and report["runtime_cleanup"] == "removed"
        and report.get("dedicated_home_ready") is True
        and len(report.get("files", {})) == 4
        and all(result["status"] == "PASS" for result in report["files"].values())
    ) else "INCOMPLETE"
    evidence = runner.redact((json.dumps(report, indent=2) + "\n").encode(), key)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(evidence)
    print(out)
    print(evidence.decode())
    if args.sandbox_actions:
        return 0 if report["step3"] == "PASS" else 1
    return 0 if report["local_checks"] == "PASS" and report["runtime_cleanup"] == "removed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
