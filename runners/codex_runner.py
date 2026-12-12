"""Launch Codex and retain execution evidence for a prepared test case."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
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
from threading import Event, Thread
import time
import tomllib
import uuid

from . import attempt_evidence, qa_evidence, telemetry
from .budget import Exhausted, Limits, remaining
from .contracts import ContractError, PlanRef, strict_json, verify_request
from .integrity import PreparedInputs, RunIntegrity, file_manifest, json_sha256, read_regular, verdict as integrity_verdict
from .recovery import LaunchBlocked, launch_gate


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
    plugin_name: str
    plugin_version: str
    source_root: Path
    invocation_mode: str
    required_tools: tuple[str, ...] = ()
    optional_tools: tuple[str, ...] = ()
    response_contains: tuple[str, ...] = ()
    response_excludes: tuple[str, ...] = ()
    required_platform: str | None = None
    network_required: bool = False
    required_env: tuple[str, ...] = ()
    max_attempts: int = 1
    retry_on: tuple[str, ...] = ()
    skip_reason: str | None = None
    batch_id: str | None = None
    attempt: int = 1
    prepared_inputs: PreparedInputs | None = None
    plan_ref: PlanRef | None = None
    first_run_id: str | None = None
    previous_run_id: str | None = None
    skill_discovery: str = "NOT_OBSERVABLE"
    response_sections: tuple[str, ...] = ()
    response_schema: dict | None = None
    forbidden_tools: tuple[str, ...] = ()
    limits: Limits = Limits()
    work_deadline: float | None = None
    rule_case: dict | None = None
    reserved_run_id: str | None = None
    preflight_path: Path | None = None
    windows_profile: str = "elevated"


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: str
    metadata_path: Path
    verdict: str = "INCONCLUSIVE"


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


def isolated_environment(home: Path, codex_home: Path | None = None) -> dict[str, str]:
    allowed = {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE",
        "LANG", "LC_ALL", "CODEX_API_KEY",
    }
    env = {key.upper(): value for key, value in os.environ.items() if key.upper() in allowed}
    env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(codex_home or home / "codex"),
               APPDATA=str(home / "appdata"), LOCALAPPDATA=str(home / "localappdata"),
               XDG_CONFIG_HOME=str(home / "config"), XDG_DATA_HOME=str(home / "data"),
               TEMP=str(home / "tmp"), TMP=str(home / "tmp"), TMPDIR=str(home / "tmp"))
    return env


def windows_codex_home(project_root: Path, *, provision: bool = False, allow_login: bool = False) -> Path:
    setting = "PLUGIN_QA_WINDOWS_CODEX_HOME"
    value = os.environ.get(setting)
    if not value or not (path := Path(value)).is_absolute():
        raise ValueError(f"Set {setting} to an absolute path for the dedicated Windows QA Codex home")
    if path.exists() and getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("The Windows QA Codex home must be a regular directory")
    path = path.resolve()
    excluded = [project_root, Path(tempfile.gettempdir()), Path.home() / ".codex"]
    if configured := os.environ.get("CODEX_HOME"):
        excluded.append(Path(configured))
    for root in excluded:
        root = root.resolve()
        if path.is_relative_to(root) or root.is_relative_to(path):
            raise ValueError("The Windows QA Codex home must be separate from the project, temp and personal Codex home")

    marker = path / ".plugin-qa-home"
    if provision:
        path.mkdir(parents=True, exist_ok=True)
        if not marker.is_file() and not any(path.iterdir()):
            marker.touch(exist_ok=False)
    if not marker.is_file() or marker.is_symlink():
        raise ValueError("Initialize an empty Windows QA Codex home with the STEP 3 verifier")
    for name in ("auth.json", "skills", ".agents", "plugins", "AGENTS.md", "AGENTS.override.md"):
        entry = path / name
        if not os.path.lexists(entry):
            continue
        if (name == "auth.json" and allow_login and entry.is_file() and
                not getattr(entry.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            continue
        raise ValueError(f"Unexpected entry in the Windows QA Codex home: {name}")
    config = path / "config.toml"
    if os.path.lexists(config):
        if config.is_symlink() or tomllib.loads(config.read_text(encoding="utf-8")) not in (
            {"windows": {"sandbox": profile}} for profile in ("elevated", "mxc")
        ):
            raise ValueError("Unexpected configuration in the dedicated Windows QA Codex home")
    if not provision and not (path / ".sandbox/setup_marker.json").is_file():
        raise ValueError("Provision the Windows QA Codex home with the STEP 3 verifier")
    return path


class RuntimeCleanupError(OSError):
    """The disposable QA workspace could not be removed."""


@contextmanager
def temporary_runtime(project_root: Path):
    temp_root = Path(tempfile.gettempdir()).resolve()
    if temp_root.is_relative_to(project_root.resolve()):
        raise ValueError("Set the system temporary directory outside the QA project")
    directory = tempfile.TemporaryDirectory(prefix="plugin-qa-", dir=temp_root)
    try:
        yield Path(directory.name).resolve()
    finally:
        try:
            directory.cleanup()
        except OSError as error:
            raise RuntimeCleanupError(str(error)) from error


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


def build_command(executable: list[str], workspace: Path, answer: Path, sandbox_mode: str,
                  windows_profile: str = "elevated") -> list[str]:
    if sandbox_mode != "read-only":
        raise ValueError("Only read-only sandboxing is supported")
    # The read-only policy alone does not select a Windows sandbox backend.
    if windows_profile not in ("elevated", "mxc") or (windows_profile == "mxc" and os.name != "nt"):
        raise ValueError("Unsupported Windows execution profile")
    windows_sandbox = ["-c", f'windows.sandbox="{windows_profile}"'] if os.name == "nt" else []
    if windows_profile == "mxc":
        systemroot = json.dumps(os.environ["SYSTEMROOT"])
        windows_sandbox += ["--disable", "apps", "-c", f"shell_environment_policy.set={{SYSTEMROOT={systemroot}}}"]
    return [
        *executable, "exec", "--cd", str(workspace), "--skip-git-repo-check",
        "--sandbox", sandbox_mode, "--ephemeral", "--ignore-user-config", "--ignore-rules",
        "--strict-config", "--disable", "plugins", "--disable", "hooks", "--disable",
        "skill_mcp_dependency_install", "-c", 'approval_policy="never"',
        "-c", "project_root_markers=[]", "-c", 'shell_environment_policy.inherit="none"',
        "-c", "skills.bundled.enabled=false", "-c", 'web_search="disabled"',
        "-c", 'cli_auth_credentials_store="file"', *windows_sandbox,
        "--color", "never", "--json",
        "--output-last-message", str(answer), "-",
    ]


def request_command(request, executable, workspace, answer):
    # Preserve the legacy default command entry point.
    extra = () if request.windows_profile == "elevated" else (request.windows_profile,)
    return build_command(executable, workspace, answer, request.sandbox_mode, *extra)


def windows_profile_record(request, command, version, *, preflight=None):
    if os.name != "nt":
        return {"requested": "NOT_APPLICABLE", "cli_argument": "NOT_APPLICABLE",
                "applied": "NOT_APPLICABLE", "consistency": "NOT_APPLICABLE"}
    options = [value.split("=", 1)[1] for flag, value in zip(command or [], (command or [])[1:])
               if flag in ("-c", "--config") and value.startswith("windows.sandbox=")]
    expected = json.dumps(request.windows_profile)
    flags = list(zip(command or [], (command or [])[1:]))
    passed = (options == [expected] and [value for flag, value in flags if flag == "--sandbox"] == ["read-only"]
              and not {"--yolo", "--dangerously-bypass-approvals-and-sandbox", "--full-auto"} & set(command or []))
    return {"requested": request.windows_profile,
            "cli_argument": options[0].strip('"') if len(options) == 1 else "NOT_OBSERVABLE",
            "applied": "NOT_OBSERVABLE", "basis": "argv" if options else "NOT_OBSERVABLE",
            "consistency": "PASS" if passed else "FAIL" if command else "NOT_OBSERVABLE",
            "sandbox_mode": request.sandbox_mode, "cli_version": version or "NOT_OBSERVABLE",
            "preflight": preflight}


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
    return parse_events(stdout)[0]


def parse_events(stdout: bytes) -> tuple[list[tuple[bytes, dict]], list[int]]:
    events = []
    invalid_lines = []
    for number, line in enumerate(stdout.splitlines(keepends=True), start=1):
        if not line.strip():
            continue
        try:
            event = strict_json(line)
        except (ValueError, UnicodeError):
            invalid_lines.append(number)
            continue
        if isinstance(event, dict) and isinstance(event.get("type"), str):
            events.append((line, event))
            if not qa_evidence.event_schema_valid(event):
                invalid_lines.append(number)
        else:
            invalid_lines.append(number)
    return events, invalid_lines


def execution_status(exit_code: int, events: list[tuple[bytes, dict]], stderr: bytes) -> str:
    errors = [event for _, event in events if event["type"] in {"error", "turn.failed"}]
    if exit_code == 0 and not any(event["type"] == "turn.failed" for event in errors):
        return "exited_zero"
    diagnostics = stderr.decode("utf-8", errors="replace") + "\n" + json.dumps(errors)
    failures = [event.get("error", event) for event in errors]
    codes = {failure["code"].casefold() for failure in failures
             if isinstance(failure, dict) and isinstance(failure.get("code"), str)}
    http = [failure.get("status_code") for failure in failures if isinstance(failure, dict)]
    auth = re.search(
        r"\b(?:HTTP\s+401|401 Unauthorized|status(?: code)?\s*:?\s*401|invalid_api_key|"
        r"authentication failed|not logged in|missing (?:openai )?api key)\b",
        diagnostics, re.IGNORECASE,
    )
    limit = re.search(
        r"\b(?:HTTP\s+429|429 Too Many Requests|status(?: code)?\s*:?\s*429|rate_limit_exceeded|"
        r"insufficient_quota|quota exceeded|usage_limit_reached|usage limit (?:reached|exceeded)|"
        r"you(?:'|’|\\u2019)ve hit your usage limit)\b",
        diagnostics, re.IGNORECASE,
    )
    auth = bool(auth or 401 in http)
    limit = bool(limit or 429 in http)
    hard_quota = bool(re.search(r"\b(?:insufficient_quota|quota exceeded|usage_limit_reached|usage limit (?:reached|exceeded))\b",
                                diagnostics, re.IGNORECASE))
    if auth and not limit:
        return "authentication_failed"
    if limit and not auth:
        if not hard_quota and (429 in http or "rate_limit_exceeded" in codes):
            return "rate_limited"
        return "usage_limited"
    if not (auth or limit) and (
        codes & {"econnreset", "econnrefused", "etimedout", "eai_again", "connection_reset", "network_timeout"}
        or re.search(r"\b(?:connection reset by peer|temporary failure in name resolution|"
                     r"connection timed out|network is unreachable)\b", diagnostics, re.IGNORECASE)
    ):
        return "transient_network_error"
    startup_error = stderr.decode("utf-8", errors="replace").casefold()
    if not events and (
        "failed to initialize in-process app-server client" in startup_error
        or "failed to initialize sqlite state runtime" in startup_error
    ):
        return "environment_unavailable" if "os error 5" in startup_error else "infrastructure_error"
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
        try:
            process.kill()
        except OSError:
            return "tree_termination_unconfirmed"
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
        self.kernel.QueryInformationJobObject.argtypes = (
            wintypes.HANDLE, wintypes.INT, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD,
        )
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def terminate(self) -> bool:
        return bool(self.kernel.TerminateJobObject(self.handle, 1))

    def quiescent(self) -> bool:
        import ctypes
        from ctypes import wintypes

        class Accounting(ctypes.Structure):
            _fields_ = [
                ("times", ctypes.c_longlong * 4),
                ("page_faults", wintypes.DWORD), ("total_processes", wintypes.DWORD),
                ("active_processes", wintypes.DWORD), ("terminated_processes", wintypes.DWORD),
            ]

        accounting = Accounting()
        deadline = time.monotonic() + 2
        while self.kernel.QueryInformationJobObject(self.handle, 1, ctypes.byref(accounting),
                                                    ctypes.sizeof(accounting), None):
            if accounting.active_processes == 0:
                return True
            if time.monotonic() >= deadline:
                break
            time.sleep(0.025)
        return False

    def close(self) -> None:
        self.kernel.CloseHandle(self.handle)


def group_quiescent(pid):
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


class LaunchInterrupted(KeyboardInterrupt):
    def __init__(self, exit_code, termination):
        self.exit_code = exit_code
        self.termination = termination


class LaunchNotStarted(OSError):
    pass


def launch(command: list[str], cwd: Path, env: dict[str, str], prompt: str,
           stdout: Path, stderr: Path, timeout: float) -> tuple[int | None, str | None]:
    with tempfile.TemporaryFile(dir=cwd.parent) as stdin, stdout.open("xb") as out, stderr.open("xb") as err:
        stdin.write(prompt.encode("utf-8"))
        stdin.seek(0)
        try:
            process = subprocess.Popen(
                command, cwd=cwd, env=env, stdin=stdin, stdout=out, stderr=err,
                start_new_session=os.name != "nt",
            )
        except OSError as error:
            raise LaunchNotStarted(str(error)) from error
        job = None
        try:
            if os.name == "nt":
                try:
                    job = WindowsProcessJob(process)
                except OSError:
                    # Some host jobs disallow nesting. Keep taskkill as a fallback.
                    pass
            code = process.wait(timeout=timeout)
            if job is not None:
                job.terminate()
                confirmed = job.quiescent()
            elif os.name == "nt":
                confirmed = False
            else:
                confirmed = group_quiescent(process.pid)
            return code, None if confirmed else "normal_exit_tree_unconfirmed"
        except subprocess.TimeoutExpired:
            cleanup = ("job_termination_requested" if job is not None and job.terminate()
                       else stop_process_tree(process))
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cleanup = "tree_termination_unconfirmed"
            if job is not None and cleanup == "job_termination_requested" and not job.quiescent():
                cleanup = "tree_termination_unconfirmed"
            if os.name != "nt" and cleanup == "tree_termination_requested" and not group_quiescent(process.pid):
                cleanup = "tree_termination_unconfirmed"
            return process.returncode, cleanup
        except KeyboardInterrupt:
            cleanup = ("job_termination_requested" if job is not None and job.terminate()
                       else stop_process_tree(process))
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cleanup = "tree_termination_unconfirmed"
            if job is not None and cleanup == "job_termination_requested" and not job.quiescent():
                cleanup = "tree_termination_unconfirmed"
            if os.name != "nt" and cleanup == "tree_termination_requested" and not group_quiescent(process.pid):
                cleanup = "tree_termination_unconfirmed"
            raise LaunchInterrupted(process.returncode, cleanup) from None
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


def publish_run_json(path: Path, value: dict, api_key: str | None, *, unique_pending: bool = False) -> str:
    """Publish a complete record in the exclusively owned run directory."""
    def clean(item):
        if isinstance(item, str):
            return redact(item.encode("utf-8"), api_key).decode("utf-8")
        if isinstance(item, dict):
            return {clean(key): clean(entry) for key, entry in item.items()}
        if isinstance(item, (list, tuple)):
            return [clean(entry) for entry in item]
        return item

    data = (json.dumps(clean(value), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    pending = path.with_name(f".{uuid.uuid4().hex[:12]}.pending") if unique_pending else path.with_suffix(".json.pending")
    with pending.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    os.replace(pending, path)
    return str(path)


@contextmanager
def preserve_live_streams(trace_dir, streams, api_key):
    """Checkpoint complete lines while the scheduled child is still running."""
    stop = Event()

    def capture():
        previous = {}
        while True:
            for path in streams:
                try:
                    with path.open("rb") as stream:
                        data = stream.read(128 * 1024)
                    data = data[:data.rfind(b"\n") + 1]
                    if not data or data == previous.get(path):
                        continue
                    target = trace_dir / f"partial-{path.name}"
                    pending = target.with_suffix(".pending")
                    safe = redact(data, api_key)
                    with pending.open("wb") as stream:
                        stream.write(safe)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(pending, target)
                    previous[path] = data
                except OSError:
                    continue
            if stop.is_set():
                return
            stop.wait(0.2)

    trace_dir.mkdir(parents=True, exist_ok=True)
    observer = Thread(target=capture, daemon=True)
    observer.start()
    try:
        yield
    finally:
        stop.set()
        observer.join(timeout=1)


def run(request: RunRequest) -> RunResult:
    run_id = request.reserved_run_id or uuid.uuid4().hex
    metadata_dir = request.artifact_root / "metadata" / run_id
    metadata_dir.mkdir(parents=True, exist_ok=False)
    metadata_path = metadata_dir / "run_metadata.json"
    if request.preflight_path is not None:
        save_artifact(metadata_dir / "preflight.json", read_regular(request.preflight_path),
                      os.environ.get("CODEX_API_KEY"))
    artifacts = {"metadata": str(metadata_path)}
    started = datetime.now(timezone.utc)
    start_clock = time.monotonic()
    version = command = workspace = exit_code = cleanup = error = runtime_cleanup_error = None
    observed_model = skill_loading = "NOT_OBSERVABLE"
    launch_attempted = staged_verified = False
    termination_confirmed = None
    process_started = "NOT_OBSERVABLE"
    auth_mode = "NOT_OBSERVABLE"
    status = "unclassified_error"
    process_status = None
    model_timeout = None
    budget_stage = None
    plan_error = None
    events = []
    trace_errors = []
    output_errors = []
    response = None
    api_key = os.environ.get("CODEX_API_KEY")
    telemetry_enabled = os.environ.get("PLUGIN_QA_CAPTURE_TELEMETRY") == "1"
    integrity = RunIntegrity(request, metadata_dir, run_id,
                             lambda path, value: publish_run_json(path, value, api_key))
    trace_dir = request.artifact_root / "traces" / run_id
    try:
        if not integrity.begin():
            raise ValueError("Initial integrity checkpoint could not be preserved")
        artifacts["profile"] = publish_run_json(
            metadata_dir / "run-profile.json", attempt_evidence.profile(request, run_id, telemetry_enabled), api_key,
        )
        verify_request(request)
        before = integrity_verdict(integrity.before.values())
        if before != "PASS":
            status = "integrity_failed" if before == "FAIL" else "integrity_blocked"
            raise ValueError("Initial integrity check did not pass")
        executable = resolve_executable(request.executable)
    except ContractError as exc:
        status, plan_error, error = "integrity_failed", exc.code, str(exc)
    except FileNotFoundError:
        status = "executable_missing"
    except OSError as exc:
        status = "infrastructure_error"
        error = str(exc)
    except (ValueError, KeyboardInterrupt) as exc:
        if isinstance(exc, KeyboardInterrupt):
            status = "interrupted"
        elif status == "unclassified_error":
            status = "integrity_blocked"
        error = str(exc)
    else:
        try:
            with (temporary_runtime(request.project_root) as session,
                  integrity.before_cleanup(session / "workspace")):
                workspace = session / "workspace"
                runtime_skill = workspace / ".agents" / "skills" / request.skill_name
                integrity.copy_started = True
                shutil.copytree(request.skill_copy, runtime_skill, symlinks=True)
                persisted = integrity.copied(workspace)
                staged_verified = integrity.staged["status"] == "PASS"
                if not staged_verified or not persisted:
                    status = "integrity_failed" if integrity.staged["status"] == "FAIL" else "integrity_blocked"
                    raise ValueError("Post-copy integrity checkpoint did not pass or could not be preserved")
                home = session / "home"
                for folder in ("codex", "tmp", "appdata", "localappdata"):
                    (home / folder).mkdir(parents=True)
                env = isolated_environment(home)
                probe_env = {key: value for key, value in env.items() if key != "CODEX_API_KEY"}
                try:
                    version_timeout = remaining(request.work_deadline, request.limits.version_seconds, "version")
                    probe = subprocess.run(
                        [*executable, "--version"], cwd=workspace, env=probe_env,
                        capture_output=True, stdin=subprocess.DEVNULL, timeout=version_timeout, check=False,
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
                answer = session / "response.md"
                command = request_command(request, executable, workspace, answer)
                if probe.returncode != 0 or version != request.verified_version:
                    status = "unsupported_cli_version"
                    error = f"Codex version probe exited {probe.returncode} or did not match the verified version"
                    for stream in ("stdout", "stderr"):
                        kind = f"version_{stream}"
                        artifacts[kind] = save_artifact(trace_dir / f"{kind}.log", getattr(probe, stream), api_key)
                elif not api_key and not os.environ.get("PLUGIN_QA_WINDOWS_CODEX_HOME"):
                    status = "authentication_unavailable"
                    error = "CODEX_API_KEY is missing in the caller environment"
                elif windows_has_user_skills():
                    status = "isolation_unavailable"
                    error = "Use a Windows QA account without entries in its .agents/skills directory"
                else:
                    if os.name == "nt":
                        try:
                            env["CODEX_HOME"] = str(windows_codex_home(request.project_root, allow_login=not api_key))
                        except (OSError, ValueError):
                            status = "isolation_unavailable"
                            raise
                    if api_key:
                        auth_mode = "api_key_environment"
                    elif os.name == "nt" and (Path(env["CODEX_HOME"]) / "auth.json").is_file():
                        auth_mode = "dedicated_codex_login"
                    else:
                        status = "authentication_unavailable"
                        raise ValueError("No API key or dedicated Codex login is available")
                    stdout, stderr = session / "stdout.log", session / "stderr.log"
                    telemetry_rows = []
                    capture = (telemetry.collect() if telemetry_enabled
                               else nullcontext(([], telemetry_rows)))
                    try:
                        with capture as (flags, telemetry_rows):
                            command[-1:-1] = flags
                            profile_record = windows_profile_record(request, command, version)
                            if profile_record["consistency"] == "FAIL" and (
                                request.windows_profile == "mxc" or "--strict-config" in command
                            ):
                                status = "isolation_unavailable"
                                raise ValueError("Windows profile and CLI command disagree")
                            if request.windows_profile == "mxc":
                                from .preflight import require_mxc
                                try:
                                    require_mxc(replace(request, preflight_path=metadata_dir / "preflight.json")
                                                if request.preflight_path else request, command, version)
                                except (OSError, ValueError, KeyError, TypeError):
                                    status = "isolation_unavailable"
                                    raise
                            persisted = integrity.before_launch(workspace)
                            verify_request(request)
                            check = integrity_verdict([integrity.pre_launch, *integrity.pre_launch_project.values()])
                            if check != "PASS" or not persisted:
                                status = "integrity_failed" if check == "FAIL" else "integrity_blocked"
                                raise ValueError("Pre-launch integrity checkpoint did not pass or could not be preserved")
                            with launch_gate(metadata_dir.parent):
                                start_index = attempt_evidence.index(
                                    request, run_id, result={"execution_status": "pending", "exit_code": None,
                                                             "termination_confirmed": None, "qa_verdict": "NOT_OBSERVABLE"},
                                    checks={"skill_staging": integrity.pre_launch["status"]}, integrity={},
                                )
                                artifacts["evidence_start"] = publish_run_json(
                                    metadata_dir / "evidence-start.json", start_index, api_key,
                                )
                                model_timeout = remaining(request.work_deadline,
                                                          min(request.timeout_seconds, request.limits.model_seconds),
                                                          "model")
                                publish_run_json(metadata_dir / "launch-reservation.json", {"run_id": run_id}, api_key)
                                launch_attempted = True
                                try:
                                    streams = (preserve_live_streams(trace_dir, (stdout, stderr), api_key)
                                               if request.reserved_run_id else nullcontext())
                                    with streams:
                                        exit_code, cleanup = launch(command, workspace, env, request.prompt,
                                                                    stdout, stderr, model_timeout)
                                    process_started = True
                                except LaunchNotStarted:
                                    process_started = False
                                    raise
                                except LaunchInterrupted as exc:
                                    process_started = True
                                    exit_code, cleanup = exc.exit_code, exc.termination
                                    raise
                                finally:
                                    termination_confirmed = process_started is False or (
                                        exit_code is not None and cleanup not in {
                                            "tree_termination_unconfirmed", "parent_termination_only",
                                            "normal_exit_tree_unconfirmed",
                                        }
                                        and not (os.name == "nt" and cleanup == "tree_termination_requested")
                                    )
                                    if not integrity.checkpoint(
                                        "process-exit", exit_code=exit_code, termination=cleanup,
                                        termination_confirmed=termination_confirmed, process_started=process_started,
                                    ):
                                        termination_confirmed = False
                                if cleanup and cleanup != "normal_exit_tree_unconfirmed":
                                    process_status = status = "timeout"
                    finally:
                        if telemetry_rows:
                            telemetry_bytes = (json.dumps(telemetry_rows, indent=2) + "\n").encode()
                            try:
                                artifacts["telemetry"] = save_artifact(trace_dir / "telemetry.json", telemetry_bytes, api_key)
                                skill_loading, observed_model = qa_evidence.skill_injection(telemetry_rows, request.skill_name)
                            except OSError as exc:
                                output_errors.append(f"Telemetry could not be preserved ({type(exc).__name__})")
                        for kind, path in (("stdout", stdout), ("stderr", stderr), ("response", answer)):
                            try:
                                data = read_regular(path)
                            except FileNotFoundError:
                                continue
                            except (OSError, ValueError) as exc:
                                output_errors.append(f"{kind} could not be read ({type(exc).__name__})")
                                continue
                            if kind == "response":
                                # Codex can precreate the output file before producing a message.
                                if not data:
                                    continue
                                destination = request.artifact_root / "responses" / run_id / path.name
                            else:
                                destination = trace_dir / path.name
                            try:
                                artifacts[kind] = save_artifact(destination, data, api_key)
                            except OSError as exc:
                                output_errors.append(f"{kind} could not be preserved ({type(exc).__name__})")
                                continue
                            if kind == "response":
                                try:
                                    response = destination.read_bytes().decode("utf-8")
                                except UnicodeDecodeError:
                                    pass
                        if "stdout" in artifacts:
                            events, trace_errors = parse_events(Path(artifacts["stdout"]).read_bytes())
                            if events:
                                event_path = Path(artifacts["stdout"]).with_name("trace.jsonl")
                                try:
                                    with event_path.open("xb") as file:
                                        for line, _ in events:
                                            file.write(line)
                                    artifacts["events"] = str(event_path)
                                except OSError as exc:
                                    output_errors.append(f"JSONL events could not be preserved ({type(exc).__name__})")
                    stderr_data = Path(artifacts["stderr"]).read_bytes() if "stderr" in artifacts else b""
                    process_status = status = ("timeout" if status == "timeout" else
                                               execution_status(exit_code, events, stderr_data))
        except ContractError as exc:
            status, plan_error, error = "integrity_failed", exc.code, str(exc)
        except LaunchBlocked as exc:
            status, error = "launch_blocked", str(exc)
        except Exhausted as exc:
            status, error, budget_stage = "budget_exhausted", str(exc), exc.stage
        except subprocess.TimeoutExpired:
            if request.work_deadline is not None and time.monotonic() >= request.work_deadline:
                status, budget_stage = "budget_exhausted", "version"
            else:
                status = "version_probe_timeout"
        except RuntimeCleanupError as exc:
            status = "cleanup_failed"
            runtime_cleanup_error = str(exc)
        except Exception as exc:
            if status in {"exited_zero", "unclassified_error"}:
                status = "runner_error"
            error = str(exc)
        except KeyboardInterrupt:
            status = "interrupted"
    finally:
        runtime_cleanup = "failed" if runtime_cleanup_error else "removed" if workspace else "not_started"
        integrity_result = integrity.finish(
            launch_attempted=launch_attempted, execution_status=status, exit_code=exit_code, termination=cleanup,
            runtime_cleanup=runtime_cleanup, runtime_cleanup_error=runtime_cleanup_error, error=error,
            artifacts=artifacts, output_errors=output_errors,
            termination_confirmed=termination_confirmed,
            plan_check={"status": "FAIL", "code": plan_error} if plan_error else
                       {"status": "PASS" if launch_attempted else "NOT_OBSERVABLE"},
        )
        if "end" in integrity.paths:
            artifacts["integrity"] = integrity.paths["end"]
        integrity_checks = {
            name: integrity_result[name]
            for name in ("original_integrity", "execution_integrity", "evidence_completeness")
        }
        try:
            evaluation = qa_evidence.evaluate(
                [event for _, event in events], status, skill_loading, response, request.required_tools,
                os.name == "nt", request.response_contains, request.response_excludes, request.optional_tools,
                trace_errors, exit_code,
                response_sections=request.response_sections, response_schema=request.response_schema,
                forbidden_tools=request.forbidden_tools, integrity=integrity_checks, output_errors=output_errors,
            )
        except Exception as exc:
            evaluation = {"verdict": "ERROR", "reason": f"QA evaluation failed ({type(exc).__name__})",
                          "error_categories": ["EVALUATOR_ERROR"], "plugin_function": qa_evidence.UNKNOWN}
        evaluation["integrity"] = integrity_checks
        if status == "launch_blocked":
            evaluation.setdefault("reason", error)
        checks = evaluation.get("checks", {})
        checks["skill_discovery"] = request.skill_discovery
        execution_profile = windows_profile_record(
            request, command, version, preflight=str(metadata_dir / "preflight.json") if request.preflight_path else None
        )
        index = attempt_evidence.index(
            request, run_id,
            result={"execution_status": status, "exit_code": exit_code,
                    "process_status": process_status or "NOT_OBSERVABLE", "termination": cleanup,
                    "termination_confirmed": termination_confirmed, "process_started": process_started,
                    "qa_verdict": evaluation["verdict"], "plugin_function": evaluation["plugin_function"],
                    "error_categories": evaluation["error_categories"],
                    "observed_cli_version": version or "NOT_OBSERVABLE", "observed_model": observed_model,
                    "auth_mode": auth_mode, "command_sha256": json_sha256(command),
                    "windows_execution_profile": execution_profile},
            checks={**checks, "skill_staging": integrity.pre_launch["status"]},
            integrity=evaluation["integrity"], trace_errors=trace_errors,
            partial_streams=status == "interrupted" or process_status == "timeout" or termination_confirmed is False,
            saved_artifacts=artifacts,
        )
        if evaluation["plugin_function"] in {"PASS", "FAIL"} and index["collection_status"] != "PASS":
            evaluation.update(verdict="INCONCLUSIVE", plugin_function=qa_evidence.UNKNOWN,
                              reason="Required indexed evidence is incomplete")
            evaluation["error_categories"] = [category for category in evaluation["error_categories"]
                                              if not category.startswith("PLUGIN_")]
            index["result"]["qa_verdict"] = evaluation["verdict"]
            index["result"]["plugin_function"] = evaluation["plugin_function"]
            index["result"]["error_categories"] = evaluation["error_categories"]
        try:
            artifacts["evidence_index"] = publish_run_json(metadata_dir / "evidence-index.json", index, api_key)
        except OSError:
            evaluation.update(verdict="ERROR", plugin_function=qa_evidence.UNKNOWN,
                              reason="Evidence index could not be published")
            evaluation["error_categories"] = ["EVIDENCE_STORAGE", *(
                category for category in evaluation["error_categories"] if not category.startswith("PLUGIN_")
            )]
        runtime_qa = evaluation["verdict"]
        if runtime_qa not in {"PASS", "FAIL", "BLOCKED"}:
            runtime_qa = "FAIL" if process_status == "unclassified_error" and exit_code else "BLOCKED"
        metadata = {
            "run_id": run_id, "target_id": request.target_id, "test_id": request.test_id,
            "batch_id": request.batch_id, "attempt": request.attempt,
            "codex_cli_version": version, "source_sha256": request.source_hash,
            "source_sha256_after": integrity_result["after"]["source"].get("sha256", "NOT_OBSERVABLE"),
            "staged_skill_verified": staged_verified, "integrity": integrity_result,
            "plugin_name": request.plugin_name, "plugin_version": request.plugin_version,
            "runtime_engine": "codex-cli", "observed_model": observed_model,
            "invocation_mode": request.invocation_mode, "auth_mode": auth_mode,
            "launch_attempted": launch_attempted,
            "stdin_sha256": hashlib.sha256(request.prompt.encode("utf-8")).hexdigest(),
            "runtime_workspace": str(workspace) if workspace else None,
            "command": command, "started_at": started.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": time.monotonic() - start_clock, "exit_code": exit_code,
            "execution_status": status, "process_status": process_status, "termination": cleanup, "error": error,
            "termination_confirmed": termination_confirmed, "evidence_collection": index["collection_status"],
            "process_started": process_started,
            "turn_completed": any(event["type"] == "turn.completed" and qa_evidence.event_schema_valid(event)
                                  for _, event in events),
            "first_run_id": index["first_run_id"], "previous_run_id": request.previous_run_id,
            "runtime_cleanup": runtime_cleanup,
            "runtime_cleanup_error": runtime_cleanup_error,
            "artifact_paths": artifacts, "platform": sys.platform,
            "os_version": (list(sys.getwindowsversion().platform_version)
                           if os.name == "nt" else os.uname().release),
            "sandbox_mode_requested": request.sandbox_mode, "skill_loading": skill_loading,
            "windows_execution_profile": execution_profile,
            "qa_evaluation": evaluation, "runtime_qa": runtime_qa,
            "budget": {"model_timeout_seconds": model_timeout, "exhausted_stage": budget_stage},
            "cost": qa_evidence.UNKNOWN,
            "token_usage": next(({
                key: event["usage"][key] for key in ("input_tokens", "cached_input_tokens", "output_tokens")
                if type(event["usage"].get(key)) is int
            } for _, event in reversed(events) if event["type"] == "turn.completed"
                 and isinstance(event.get("usage"), dict) and qa_evidence.event_schema_valid(event)), "NOT_OBSERVABLE"),
        }
        if request.plan_ref:
            metadata["schema_version"] = request.plan_ref.schema_version
            metadata["plan_ref"] = request.plan_ref.record()
            metadata["plan_check"] = integrity_result["plan_check"]
        try:
            publish_run_json(metadata_path, metadata, api_key)
        except OSError:
            return_metadata = Path(integrity.paths.get("end", artifacts.get("evidence_index", metadata_dir / "integrity-start.json")))
        else:
            return_metadata = metadata_path
    if return_metadata != metadata_path:
        return RunResult(run_id, status, return_metadata, "ERROR")
    return RunResult(run_id, status, metadata_path, evaluation["verdict"])
