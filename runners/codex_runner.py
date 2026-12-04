"""Launch Codex and retain execution evidence for a prepared test case."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid


@dataclass(frozen=True)
class RunRequest:
    project_root: Path
    artifact_root: Path
    executable: str
    verified_version: str
    timeout_seconds: int
    sandbox_mode: str
    target_id: str
    test_id: str
    skill_name: str
    skill_copy: Path
    skill_manifest: dict[str, tuple[int, str]]
    source_hash: str
    prompt: str


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: str
    metadata_path: Path


def file_manifest(root: Path) -> dict[str, tuple[int, str]]:
    if not root.is_dir():
        raise ValueError(f"Required directory missing: {root}")
    if root.is_symlink() or getattr(root.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Snapshot root must be a regular directory: {root}")
    files = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        if path.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Links are unsupported in the source snapshot: {path.relative_to(root)}")
        if path.is_dir():
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Expected a regular file: {path.relative_to(root)}")
        files[path.relative_to(root).as_posix()] = (
            info.st_size, hashlib.sha256(path.read_bytes()).hexdigest()
        )
    return files


def resolve_executable(value: str) -> list[str]:
    candidates = [value]
    if os.name == "nt" and not Path(value).suffix:
        candidates = [f"{value}.exe", f"{value}.cmd", value]
    for candidate in candidates:
        found = shutil.which(candidate)
        if found is None:
            continue
        path = Path(found).resolve()
        if os.name != "nt" or path.suffix.lower() == ".exe":
            return [str(path)]
        if path.suffix.lower() == ".cmd":
            # Run the installed npm JS entry point without cmd.exe argument expansion.
            launcher = path.parent / "node_modules/@openai/codex/bin/codex.js"
            local_node = path.parent / "node.exe"
            node = str(local_node) if local_node.is_file() else shutil.which("node.exe")
            if launcher.is_file() and node:
                return [str(Path(node).resolve()), str(launcher)]
    raise FileNotFoundError("Codex executable missing. Install the CLI or configure its native executable.")


def isolated_environment(home: Path) -> dict[str, str]:
    allowed = {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE",
        "LANG", "LC_ALL", "CODEX_API_KEY",
    }
    env = {key.upper(): value for key, value in os.environ.items() if key.upper() in allowed}
    env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / "codex"),
               APPDATA=str(home / "appdata"), LOCALAPPDATA=str(home / "localappdata"),
               XDG_CONFIG_HOME=str(home / "config"), XDG_DATA_HOME=str(home / "data"),
               TEMP=str(home / "tmp"), TMP=str(home / "tmp"), TMPDIR=str(home / "tmp"))
    return env


def windows_has_user_skills() -> bool:
    if os.name != "nt":
        return False
    import ctypes

    # Match the Known Folder API used by the Codex skill resolver.
    profile_id = uuid.UUID("5e6c858f-0e22-4760-9afe-ea3317b67173")  # FOLDERID_Profile
    folder_guid = (ctypes.c_ubyte * 16).from_buffer_copy(profile_id.bytes_le)
    profile = ctypes.c_void_p()
    result = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder_guid), 0, None, ctypes.byref(profile))
    try:
        if result != 0 or not profile.value:
            raise OSError("Unable to verify the Windows account Skill directory")
        skills = Path(ctypes.wstring_at(profile.value)) / ".agents" / "skills"
    finally:
        if profile.value:
            ctypes.windll.ole32.CoTaskMemFree(profile)
    try:
        return next(skills.iterdir(), None) is not None
    except FileNotFoundError:
        return False


def build_command(executable: list[str], workspace: Path, answer: Path, sandbox_mode: str) -> list[str]:
    if sandbox_mode != "read-only":
        raise ValueError("Only read-only sandboxing is supported")
    # The read-only policy alone does not select a Windows sandbox backend.
    windows_sandbox = ["-c", 'windows.sandbox="unelevated"'] if os.name == "nt" else []
    return [
        *executable, "exec", "--cd", str(workspace), "--skip-git-repo-check",
        "--sandbox", sandbox_mode, "--ephemeral", "--ignore-user-config", "--ignore-rules",
        "--strict-config", "--disable", "plugins", "--disable", "hooks", "--disable",
        "skill_mcp_dependency_install", "-c", 'approval_policy="never"',
        "-c", "project_root_markers=[]", "-c", 'shell_environment_policy.inherit="none"',
        "-c", "skills.bundled.enabled=false", "-c", 'web_search="disabled"', *windows_sandbox,
        "--color", "never", "--json",
        "--output-last-message", str(answer), "-",
    ]


SECRET_PATTERNS = (
    rb"(?i)(\bbearer[ \t]+)[A-Za-z0-9._~+/=-]+",
    rb"\b(?:sk-[A-Za-z0-9_-]{6,}|eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)",
    rb'''(?i)((?:\\?["'])?(?:access_token|refresh_token|id_token|api_key|password|client_secret|authorization)(?:\\?["'])?\s*[:=]\s*(?:\\?["'])?)[^ \t\r\n"',}\\\]]+''',
)


def redact(data: bytes, api_key: str | None) -> bytes:
    if api_key:
        data = data.replace(api_key.encode("utf-8"), b"[REDACTED]")
        escaped_key = json.dumps(api_key, ensure_ascii=True)[1:-1].encode("ascii")
        data = data.replace(escaped_key, b"[REDACTED]")
    for pattern in SECRET_PATTERNS:
        data = re.sub(pattern, lambda match: (match[1] if match.lastindex else b"") + b"[REDACTED]", data)
    return data


def extract_events(stdout: bytes) -> list[tuple[bytes, dict]]:
    events = []
    for line in stdout.splitlines(keepends=True):
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(event, dict) and isinstance(event.get("type"), str):
            events.append((line, event))
    return events


def execution_status(exit_code: int, events: list[tuple[bytes, dict]], stderr: bytes) -> str:
    errors = [event for _, event in events if event["type"] in {"error", "turn.failed"}]
    if exit_code == 0 and not any(event["type"] == "turn.failed" for event in errors):
        return "exited_zero"
    diagnostics = stderr.decode("utf-8", errors="replace") + "\n" + json.dumps(errors)
    auth = re.search(
        r"\b(?:401 Unauthorized|status(?: code)?\s*:?\s*401|invalid_api_key|"
        r"authentication failed|not logged in|missing (?:openai )?api key)\b",
        diagnostics, re.IGNORECASE,
    )
    limit = re.search(
        r"\b(?:429 Too Many Requests|status(?: code)?\s*:?\s*429|rate_limit_exceeded|"
        r"insufficient_quota|usage_limit_reached|usage limit (?:reached|exceeded)|"
        r"you(?:'|’|\\u2019)ve hit your usage limit)\b",
        diagnostics, re.IGNORECASE,
    )
    if auth and not limit:
        return "authentication_failed"
    if limit and not auth:
        return "usage_limited"
    return "unclassified_error"


def stop_process_tree(process: subprocess.Popen) -> str:
    """Attempt tree termination and bound teardown time even if handles remain open."""
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/taskkill.exe"
        try:
            result = subprocess.run(
                [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, check=False,
            )
            if result.returncode == 0:
                return "tree_termination_requested"
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            process.kill()
        except OSError:
            return "tree_termination_unconfirmed"
        return "parent_termination_only"

    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return "process_group_gone"
    except OSError:
        process.kill()
        return "parent_termination_only"
    return "tree_termination_requested"


class WindowsProcessJob:
    """Track Windows descendants without relying on taskkill's process enumeration."""

    def __init__(self, process: subprocess.Popen):
        import ctypes
        from ctypes import wintypes

        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        self.kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        self.kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def terminate(self) -> bool:
        return bool(self.kernel.TerminateJobObject(self.handle, 1))

    def close(self) -> None:
        self.kernel.CloseHandle(self.handle)


def launch(command: list[str], cwd: Path, env: dict[str, str], prompt: str,
           stdout: Path, stderr: Path, timeout: int) -> tuple[int | None, str | None]:
    with tempfile.TemporaryFile(dir=cwd.parent) as stdin, stdout.open("xb") as out, stderr.open("xb") as err:
        stdin.write(prompt.encode("utf-8"))
        stdin.seek(0)
        process = subprocess.Popen(
            command, cwd=cwd, env=env, stdin=stdin, stdout=out, stderr=err,
            start_new_session=os.name != "nt",
        )
        job = None
        try:
            if os.name == "nt":
                try:
                    job = WindowsProcessJob(process)
                except OSError:
                    # Some host jobs disallow nesting. Keep taskkill as a fallback.
                    pass
            return process.wait(timeout=timeout), None
        except subprocess.TimeoutExpired:
            cleanup = ("job_termination_requested" if job is not None and job.terminate()
                       else stop_process_tree(process))
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cleanup = "tree_termination_unconfirmed"
            return process.returncode, cleanup
        except KeyboardInterrupt:
            if job is None or not job.terminate():
                stop_process_tree(process)
            raise
        finally:
            if job is not None:
                try:
                    job.terminate()
                finally:
                    job.close()


def save_artifact(path: Path, data: bytes, api_key: str | None) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as file:
        file.write(redact(data, api_key))
    return str(path)


def run(request: RunRequest) -> RunResult:
    run_id = uuid.uuid4().hex
    metadata_dir = request.artifact_root / "metadata" / run_id
    metadata_dir.mkdir(parents=True, exist_ok=False)
    metadata_path = metadata_dir / "run.json"
    artifacts = {"metadata": str(metadata_path)}
    started = datetime.now(timezone.utc)
    start_clock = time.monotonic()
    version = command = workspace = exit_code = cleanup = error = None
    status = "unclassified_error"
    api_key = os.environ.get("CODEX_API_KEY")
    trace_dir = request.artifact_root / "traces" / run_id
    try:
        executable = resolve_executable(request.executable)
    except FileNotFoundError:
        status = "executable_missing"
    else:
        try:
            temp_root = Path(tempfile.gettempdir()).resolve()
            if temp_root.is_relative_to(request.project_root.resolve()):
                raise ValueError("Set the system temporary directory outside the QA project")
            with tempfile.TemporaryDirectory(prefix="plugin-qa-", dir=temp_root) as directory:
                session = Path(directory).resolve()
                workspace = session / "workspace"
                runtime_skill = workspace / ".agents" / "skills" / request.skill_name
                if file_manifest(request.skill_copy) != request.skill_manifest:
                    raise ValueError("Runtime Skill copy changed after verification")
                shutil.copytree(request.skill_copy, runtime_skill)
                if file_manifest(runtime_skill) != request.skill_manifest:
                    raise ValueError("Staged Skill files differ from the verified manifest")
                home = session / "home"
                for folder in ("codex", "tmp", "appdata", "localappdata"):
                    (home / folder).mkdir(parents=True)
                env = isolated_environment(home)
                probe_env = {key: value for key, value in env.items() if key != "CODEX_API_KEY"}
                try:
                    probe = subprocess.run(
                        [*executable, "--version"], cwd=workspace, env=probe_env,
                        capture_output=True, stdin=subprocess.DEVNULL, timeout=10, check=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    for stream in ("stdout", "stderr"):
                        data = getattr(exc, stream)
                        if data is not None:
                            kind = f"version_{stream}"
                            artifacts[kind] = save_artifact(trace_dir / f"{kind}.log", data, api_key)
                    raise
                match = re.fullmatch(rb"codex-cli ([0-9A-Za-z.+-]+)\s*", probe.stdout)
                version = match[1].decode("ascii") if match else None
                answer = session / "response.txt"
                command = build_command(executable, workspace, answer, request.sandbox_mode)
                if probe.returncode != 0 or version != request.verified_version:
                    status = "unsupported_cli_version"
                    error = f"Codex version probe exited {probe.returncode} or did not match the verified version"
                    for stream in ("stdout", "stderr"):
                        kind = f"version_{stream}"
                        artifacts[kind] = save_artifact(trace_dir / f"{kind}.log", getattr(probe, stream), api_key)
                elif not api_key:
                    status = "authentication_unavailable"
                    error = "CODEX_API_KEY is missing in the caller environment"
                elif windows_has_user_skills():
                    status = "isolation_unavailable"
                    error = "Use a Windows QA account without entries in its .agents/skills directory"
                else:
                    stdout, stderr = session / "stdout.log", session / "stderr.log"
                    events = []
                    try:
                        exit_code, cleanup = launch(command, workspace, env, request.prompt,
                                                    stdout, stderr, request.timeout_seconds)
                    finally:
                        for kind, path in (("stdout", stdout), ("stderr", stderr), ("response", answer)):
                            if not path.is_file():
                                continue
                            data = path.read_bytes()
                            if kind == "response":
                                # Codex can precreate the output file before producing a message.
                                if not data:
                                    continue
                                destination = request.artifact_root / "responses" / run_id / path.name
                            else:
                                destination = trace_dir / path.name
                            artifacts[kind] = save_artifact(destination, data, api_key)
                        if "stdout" in artifacts:
                            events = extract_events(Path(artifacts["stdout"]).read_bytes())
                            if events:
                                event_path = Path(artifacts["stdout"]).with_name("events.jsonl")
                                with event_path.open("xb") as file:
                                    for line, _ in events:
                                        file.write(line)
                                artifacts["events"] = str(event_path)
                    stderr_data = Path(artifacts["stderr"]).read_bytes()
                    status = ("timeout" if cleanup else
                              execution_status(exit_code, events, stderr_data))
        except subprocess.TimeoutExpired:
            status = "version_probe_timeout"
        except (OSError, ValueError) as exc:
            error = str(exc)
        except KeyboardInterrupt:
            status = "interrupted"
    finally:
        metadata = {
            "run_id": run_id, "target_id": request.target_id, "test_id": request.test_id,
            "codex_cli_version": version, "source_sha256": request.source_hash,
            "runtime_workspace": str(workspace) if workspace else None,
            "command": command, "started_at": started.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": time.monotonic() - start_clock, "exit_code": exit_code,
            "execution_status": status, "termination": cleanup, "error": error,
            "artifact_paths": artifacts, "platform": sys.platform,
            "os_version": (list(sys.getwindowsversion().platform_version)
                           if os.name == "nt" else os.uname().release),
            "sandbox_mode_requested": request.sandbox_mode, "skill_loading": "unverified",
            "qa_evaluation": "not_run",
        }
        with metadata_path.open("xb") as file:
            file.write(redact(json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"), api_key))
            file.write(b"\n")
    return RunResult(run_id, status, metadata_path)
