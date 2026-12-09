"""Check the environment with the same isolation used for inference."""

import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import tempfile
from threading import Thread
import time

from . import codex_runner as runner
from .budget import Exhausted, remaining
from .qa_evidence import PROVIDER_INIT_ERROR, UNKNOWN


MARKER = "PLUGIN_QA_READ_OK"
COMMON_CHECKS = ("cli", "authentication", "skill", "workspace", "artifact_storage", "sandbox_engine")


def result(status, detail):
    return {"status": status, "detail": detail}


def read_lines(stream, lines):
    try:
        for line in stream:
            lines.put(line)
    finally:
        lines.put(None)


def rpc(process, lines, deadline, method, params=None, request_id=None):
    rpc_deadline = time.monotonic() + remaining(deadline, 5, "preflight")
    message = {"method": method}
    if params is not None:
        message["params"] = params
    if request_id is not None:
        message["id"] = request_id
    process.stdin.write(json.dumps(message) + "\n")
    process.stdin.flush()
    if request_id is None:
        return None
    while (wait := rpc_deadline - time.monotonic()) > 0:
        line = lines.get(timeout=wait)
        if line is None:
            raise RuntimeError(f"Codex app-server exited during {method}")
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise ValueError("Codex app-server returned a non-object message")
        if reply.get("id") == request_id:
            return reply
    raise RuntimeError(f"No matching response for {method}")


def sandbox_probes(request, cli, workspace, env, log_path, checks, deadline):
    remaining(deadline, 5, "preflight")
    command = runner.build_command(cli, workspace, workspace / "unused.md", request.sandbox_mode)
    settings = command[command.index("--strict-config"):command.index("--color")]
    with log_path.open("wb") as stderr, subprocess.Popen(
        [*cli, "app-server", *settings], cwd=workspace, env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
        text=True, encoding="utf-8",
    ) as process:
        lines = Queue()
        Thread(target=read_lines, args=(process.stdout, lines), daemon=True).start()
        try:
            initialized = rpc(process, lines, deadline, "initialize", {
                "clientInfo": {"name": "plugin-qa-preflight", "version": "1"},
            }, 1)
            if "result" not in initialized:
                raise RuntimeError("Codex app-server rejected initialize")
            rpc(process, lines, deadline, "initialized")
            checks["sandbox_engine"] = result("PASS", "Codex app-server initialized with the QA settings")
            try:
                reply = rpc(process, lines, deadline, "skills/list", {"cwds": [str(workspace)], "forceReload": True}, 5)
                locations = reply["result"]["data"]
                skills = [skill for location in locations for skill in location["skills"]]
                errors = sum(len(location["errors"]) for location in locations)
                staged = workspace / ".agents" / "skills" / request.skill_name / "SKILL.md"
                found = any(skill["name"] == request.skill_name and skill["enabled"] is True
                            and Path(skill["path"]).resolve() == staged.resolve() for skill in skills)
                checks["skill_discovery"] = {
                    **result("PASS" if found and len(skills) == 1 and not errors else "BLOCKED",
                             "App-server skills/list checked the enabled staged Skill and additional entries"),
                    "listed_count": len(skills), "error_count": errors, "staged_skill_found": found,
                }
            except (Empty, OSError, ValueError, TypeError, RuntimeError, KeyError):
                remaining(deadline, 5, "preflight")
                checks["skill_discovery"] = result(UNKNOWN, "App-server Skill discovery evidence unavailable")
            if os.name != "nt":
                return
            system = Path(env["SYSTEMROOT"]) / "System32"
            powershell = str(system / "WindowsPowerShell/v1.0/powershell.exe")
            probes = {
                "cmd": [str(system / "cmd.exe"), "/d", "/c", "type preflight.txt"],
                "powershell_start": [powershell, "-NoProfile", "-NonInteractive", "-Command",
                                     "Write-Output PLUGIN_QA_READ_OK"],
                "powershell_read": [powershell, "-NoProfile", "-NonInteractive", "-Command",
                                    "Get-Content -LiteralPath 'preflight.txt'"],
            }
            for request_id, (name, argv) in enumerate(probes.items(), start=2):
                try:
                    reply = rpc(process, lines, deadline, "command/exec", {
                        "command": argv, "cwd": str(workspace),
                        "timeoutMs": max(1, int(1000 * remaining(deadline, 3, "preflight"))),
                        "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                    }, request_id)
                except (Empty, OSError, ValueError, RuntimeError) as error:
                    remaining(deadline, 5, "preflight")
                    checks[name] = result("BLOCKED", str(error) or type(error).__name__)
                    continue
                data = reply.get("result")
                data = data if isinstance(data, dict) else {}
                code = data.get("exitCode", UNKNOWN)
                stdout = data.get("stdout") if isinstance(data.get("stdout"), str) else ""
                stderr = data.get("stderr") if isinstance(data.get("stderr"), str) else ""
                check = result("PASS", "Marker verified") if (
                    code == 0 and MARKER in stdout.splitlines()
                ) else result("BLOCKED", "Read-only command did not return the marker")
                if not data and isinstance(reply.get("error"), dict):
                    check["detail"] = str(reply["error"].get("message", check["detail"]))[:400]
                check["exit_code"] = code
                if PROVIDER_INIT_ERROR.search(stderr.replace("\0", "")):
                    check["error_code"] = "0x8009001D"
                if stderr:
                    check["stderr_excerpt"] = stderr[:400]
                checks[name] = check
            checks["powershell"] = result(
                "PASS" if all(checks[key]["status"] == "PASS" for key in ("powershell_start", "powershell_read"))
                else "BLOCKED", "Requires both PowerShell startup and fixed-file read",
            )
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=max(0, min(3, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            if process.returncode and checks["sandbox_engine"]["status"] == "PASS":
                checks["sandbox_engine"] = result("BLOCKED", f"Codex app-server exited {process.returncode}")


def inspect(request, batch_dir, needed_env):
    deadline = time.monotonic() + remaining(request.work_deadline, request.limits.preflight_seconds, "preflight")
    checks = {name: result(UNKNOWN, "No probe result") for name in (*COMMON_CHECKS, "cmd", "powershell")}
    checks["sandbox_network"] = result(
        "BLOCKED", "Sandboxed network is disabled by the QA policy",
    )
    checks["environment_variables"] = {name: bool(os.environ.get(name)) for name in sorted(needed_env)}
    key = os.environ.get("CODEX_API_KEY")
    stage = "artifact_storage"
    try:
        # The batch directory is created exclusively. This write verifies it before any test launches.
        runner.save_artifact(batch_dir / "storage-check.txt", b"PLUGIN_QA_STORAGE_OK\n", key)
        for name in ("traces", "responses"):
            output_dir = request.artifact_root / name
            output_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=output_dir) as probe:
                probe.write(b"PLUGIN_QA_STORAGE_OK")
                probe.flush()
        checks[stage] = result("PASS", "Preflight evidence written")
        stage = "skill"
        if runner.file_manifest(request.skill_copy) != request.skill_manifest:
            raise ValueError("Skill copy differs from its verified manifest")
        checks[stage] = result("PASS", "Verified Skill is readable")
        stage = "workspace"
        with runner.temporary_runtime(request.project_root) as session:
            workspace = session / "workspace"
            workspace.mkdir()
            shutil.copytree(request.skill_copy, workspace / ".agents" / "skills" / request.skill_name, symlinks=True)
            (workspace / "preflight.txt").write_text(MARKER + "\n", encoding="ascii")
            home = session / "home"
            for name in ("codex", "tmp", "appdata", "localappdata"):
                (home / name).mkdir(parents=True)
            checks[stage] = result("PASS", "Disposable workspace and fixture are writable")
            env = runner.isolated_environment(home)
            env.pop("CODEX_API_KEY", None)
            stage = "cli"
            cli = runner.resolve_executable(request.executable)
            version = subprocess.run([*cli, "--version"], cwd=workspace, env=env, stdin=subprocess.DEVNULL,
                                     capture_output=True,
                                     timeout=remaining(deadline, request.limits.version_seconds, "preflight"))
            if version.stderr:
                runner.save_artifact(batch_dir / "preflight-version.stderr.log", version.stderr, key)
            if version.returncode or version.stdout.strip() != f"codex-cli {request.verified_version}".encode():
                runner.save_artifact(batch_dir / "preflight-version.stdout.log", version.stdout, key)
                raise ValueError("Installed CLI did not match the verified version")
            checks[stage] = result("PASS", f"codex-cli {request.verified_version}")
            stage = "sandbox_engine"
            if runner.windows_has_user_skills():
                raise ValueError("The Windows account Skill directory is not empty")
            if os.name == "nt":
                env["CODEX_HOME"] = str(runner.windows_codex_home(request.project_root, allow_login=not key))
            has_login = os.name == "nt" and (Path(env["CODEX_HOME"]) / "auth.json").is_file()
            configured = bool(key or has_login)
            checks["authentication"] = result(
                "PASS" if configured else "BLOCKED",
                "Credential configuration present; validity requires a runtime response" if configured
                else "No configured API key or dedicated QA login",
            )
            checks["credential_sources"] = {"api_key_present": bool(key), "dedicated_login_present": has_login}
            log = session / "app-server.stderr"
            try:
                sandbox_probes(request, cli, workspace, env, log, checks, deadline)
            finally:
                if log.is_file():
                    runner.save_artifact(batch_dir / "preflight-app-server.stderr.log", log.read_bytes(), key)
            stage = "workspace"
    except (OSError, ValueError, RuntimeError, Empty, subprocess.TimeoutExpired) as error:
        checks[stage] = result("BLOCKED", str(error) or type(error).__name__)
        if isinstance(error, subprocess.TimeoutExpired):
            for stream in ("stdout", "stderr"):
                if (data := getattr(error, stream)) is not None:
                    runner.save_artifact(batch_dir / f"preflight-version.{stream}.log", data, key)
    if time.monotonic() >= deadline:
        checks["budget"] = result("BLOCKED", "BUDGET_EXHAUSTED: preflight")
    return checks
