"""Retain diagnostics from disposable local fixtures when a test fails."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys
import traceback
from uuid import uuid4

from runners.codex_runner import redact


SUITE_ID = uuid4().hex
FIXTURE_ROOTS = ("metadata", "traces", "responses", "schedules")


def now():
    return datetime.now(timezone.utc).isoformat()


def regular_local_path(path, kind):
    info = path.lstat()
    return kind(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


class FixtureEvidence:
    def __init__(self, output, test_id, root):
        self.output = output
        self.test_id = test_id
        self.root = root
        self.started_at = now()
        self.processes = []
        # Keep values only in memory for scrubbing. The environment is never serialized.
        self.secrets = tuple(value for key, value in os.environ.items()
                             if value and any(word in key.upper() for word in (
                                 "TOKEN", "PASSWORD", "PASSWD", "SECRET", "API_KEY", "ACCESS_KEY",
                                 "PRIVATE_KEY", "AUTH", "CREDENTIAL",
                             )))

    def safe(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8", errors="backslashreplace")
        for secret in self.secrets:
            data = redact(data, secret)
        return redact(data, None)

    def run(self, command, **kwargs):
        entry = {"command": [self.safe(arg).decode("utf-8", errors="replace") for arg in command],
                 "started_at": now(), "exit_code": None, "timeout": False,
                 "timeout_seconds": kwargs.get("timeout"), "stdout": None, "stderr": None}
        self.processes.append(entry)
        try:
            result = subprocess.run(command, **kwargs)
        except subprocess.TimeoutExpired as error:
            entry.update(timeout=True, stdout=error.stdout, stderr=error.stderr)
            raise
        else:
            entry.update(exit_code=result.returncode, stdout=result.stdout, stderr=result.stderr)
            return result
        finally:
            entry["finished_at"] = now()

    def retain(self, error):
        ended_at = now()
        destination = self.output / SUITE_ID[:12] / uuid4().hex[:12]
        destination.mkdir(parents=True)
        errors, copied, cases, configuration = [], [], [], {}

        def save(source):
            if not regular_local_path(source, stat.S_ISREG):
                return
            relative = source.relative_to(self.root).as_posix()
            raw = source.read_bytes()
            safe = self.safe(raw)
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(safe)
            copied.append({"path": relative, "sha256": hashlib.sha256(safe).hexdigest(), "redacted": raw != safe})
            if source.name == "run_metadata.json":
                run = json.loads(raw)
                cases.append({**{key: run.get(key) for key in ("test_id", "run_id", "batch_id", "attempt",
                               "exit_code", "process_status", "termination_confirmed", "started_at", "finished_at")},
                              "timeout": run.get("process_status") == "timeout"})

        def walk_error(failure, path=None):
            errors.append({"type": type(failure).__name__, "path": str(path or failure.filename)})

        def local_directory(path):
            try:
                return regular_local_path(path, stat.S_ISDIR)
            except OSError as failure:
                walk_error(failure, path)
                return False

        for name in FIXTURE_ROOTS:
            start = self.root / "artifacts" / name
            if not start.exists():
                continue
            if not all(local_directory(path) for path in (start.parent, start)):
                continue
            for folder, dirs, files in os.walk(start, onerror=walk_error):
                base = Path(folder)
                dirs[:] = [name for name in sorted(dirs) if local_directory(base / name)]
                for filename in sorted(files):
                    path = base / filename
                    if path.suffix not in (".json", ".jsonl", ".log", ".md") or path.stem.lower() in (
                        "auth", "credentials", "token", "tokens", "secrets",
                    ):
                        continue
                    try:
                        save(path)
                    except (OSError, ValueError) as failure:
                        walk_error(failure, path)

        for relative in ("config/qa-config.yaml", "frozen.json", "approved.json", "unified-plan.json", "unified-judge.json"):
            source = self.root / relative
            try:
                if source.is_file() and regular_local_path(source, stat.S_ISREG):
                    configuration[relative] = hashlib.sha256(source.read_bytes()).hexdigest()
                    if relative == "unified-judge.json":
                        save(source)
            except OSError as failure:
                walk_error(failure, source)

        processes = []
        for number, entry in enumerate(self.processes, 1):
            record = dict(entry)
            for stream in ("stdout", "stderr"):
                data = record[stream]
                if data is not None:
                    filename = f"process-{number}-{stream}.log"
                    (destination / filename).write_bytes(self.safe(data))
                    record[stream] = filename
            processes.append(record)
        stack = "".join(traceback.format_exception(error))
        (destination / "exception.log").write_bytes(self.safe(stack))
        environment = {"platform": platform.platform(), "python": sys.version,
                       "telemetry_requested": os.environ.get("PLUGIN_QA_CAPTURE_TELEMETRY") == "1"}
        environment_digest = hashlib.sha256(self.safe(json.dumps(environment, sort_keys=True))).hexdigest()
        summary = {"suite_id": SUITE_ID, "test_id": self.test_id, "case_attempts": cases,
                   "started_at": self.started_at, "finished_at": ended_at, "subprocesses": processes,
                   "exception_type": type(error).__name__, "stack_trace": "exception.log",
                   "environment": environment, "environment_sha256": environment_digest,
                   "configuration_sha256": configuration, "artifacts": copied, "collection_errors": errors}
        # Sanitize string values before JSON encoding to preserve the manifest schema.
        def sanitize(value):
            if isinstance(value, str):
                return self.safe(value).decode("utf-8", errors="replace")
            if isinstance(value, dict):
                return {sanitize(key): sanitize(item) for key, item in value.items()}
            if isinstance(value, list):
                return [sanitize(item) for item in value]
            return value

        (destination / "failure.json").write_text(json.dumps(sanitize(summary), indent=2), encoding="utf-8")
        return destination


@contextmanager
def preserve_failure(output, test_id, root):
    capture = FixtureEvidence(output, test_id, root)
    try:
        yield capture
    except (Exception, KeyboardInterrupt) as error:
        try:
            evidence = capture.retain(error)
        except OSError as failure:
            error.add_note(f"Fixture evidence could not be saved ({type(failure).__name__}).")
        else:
            error.add_note(f"Fixture failure evidence saved at {evidence}")
        raise
