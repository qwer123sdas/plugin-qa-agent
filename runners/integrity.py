"""Run-scoped SHA-256 checkpoints. Evidence contains digests, not file contents."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat


UNKNOWN = "NOT_OBSERVABLE"


class SnapshotViolation(ValueError):
    """A required path is missing or is not a regular file or directory."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_sha256(value) -> str:
    # Keep the original runner's aggregate format for source manifests.
    return sha256(json.dumps(value, sort_keys=True).encode("utf-8"))


def regular(path: Path, is_type):
    info = path.lstat()
    if not is_type(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise SnapshotViolation("Expected a regular path without links or reparse points")
    return info


def relative_parts(location):
    parts = location.split("/") if isinstance(location, str) else ()
    if not parts or any(
        part in ("", ".", "..") or re.search(r'[\\:*?"<>|\x00-\x1f]', part)
        or part.endswith((".", " "))
        for part in parts
    ):
        raise SnapshotViolation("Invalid package-relative or project-relative path")
    return parts


def checked_path(root, location, is_type):
    parts = relative_parts(location)
    regular(root, stat.S_ISDIR)
    path = root
    for part in parts[:-1]:
        path /= part
        regular(path, stat.S_ISDIR)
    path /= parts[-1]
    info = regular(path, is_type)
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        raise SnapshotViolation("Unexpected hard link")
    return path


def read_regular(path: Path) -> bytes:
    regular(path, stat.S_ISREG)
    return path.read_bytes()


def file_manifest(root: Path) -> dict[str, tuple[int, str]]:
    try:
        regular(root, stat.S_ISDIR)
    except FileNotFoundError as error:
        raise SnapshotViolation("Required directory is missing") from error
    files = {}

    def walk(directory):
        # pathlib.rglob can suppress directory enumeration errors on some Python versions.
        for path in sorted(directory.iterdir()):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise SnapshotViolation("Unexpected link or reparse point")
            if stat.S_ISDIR(info.st_mode):
                walk(path)
            else:
                if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                    raise SnapshotViolation("Unexpected hard link")
                data = read_regular(path)
                files[path.relative_to(root).as_posix()] = (len(data), sha256(data))

    walk(root)
    return files


@dataclass(frozen=True)
class PreparedInputs:
    source_manifest: dict[str, tuple[int, str]]
    metadata_path: Path
    metadata_sha256: str
    dataset_path: Path
    dataset_sha256: str
    input_sha256: str
    expected_sha256: str


def unavailable(reason):
    return {"status": UNKNOWN, "reason": reason}


def observe(read, expected, *, manifest=False):
    try:
        value = read()
    except (FileNotFoundError, SnapshotViolation) as error:
        return {"status": "FAIL", "observation": UNKNOWN,
                "reason": str(error) if isinstance(error, SnapshotViolation) else "Required path is missing"}
    except OSError as error:
        return unavailable(f"Read failed ({type(error).__name__}, errno={error.errno})")
    result = {"status": "PASS" if value == expected else "FAIL",
              "sha256": json_sha256(value) if manifest else value}
    if manifest:
        result["files"] = value
        if value != expected:
            result["differences"] = {
                "missing": sorted(expected.keys() - value.keys()),
                "added": sorted(value.keys() - expected.keys()),
                "changed": sorted(key for key in value.keys() & expected.keys() if value[key] != expected[key]),
            }
    elif value != expected:
        result["expected_sha256"] = expected
    return result


def verdict(checks):
    statuses = {check["status"] for check in checks}
    if "FAIL" in statuses:
        return "FAIL"
    return "PASS" if statuses == {"PASS"} else "BLOCKED"


class RunIntegrity:
    def __init__(self, request, directory, run_id, publish):
        self.request = request
        self.directory = directory
        self.run_id = run_id
        self.publish = publish
        self.paths = {}
        self.errors = {}
        self.staged = unavailable("Workspace copying did not reach the post-copy checkpoint")
        self.pre_launch = unavailable("Runtime launch preparation did not reach the pre-launch checkpoint")
        self.pre_launch_project = None
        self.pre_cleanup = unavailable("An allocated Workspace did not reach the pre-cleanup checkpoint")
        self.copy_started = False
        prefix = f".agents/skills/{request.skill_name}/"
        self.workspace_manifest = {prefix + key: value for key, value in request.skill_manifest.items()}

    @staticmethod
    def source_snapshot(root, source_root, source_manifest, metadata_path, metadata_sha256):
        def read_source():
            path = checked_path(root, source_root.relative_to(root).as_posix(), stat.S_ISDIR)
            return file_manifest(path)

        def read_metadata():
            path = checked_path(root, metadata_path.relative_to(root).as_posix(), stat.S_ISREG)
            return sha256(read_regular(path))

        return {
            "source": observe(read_source, source_manifest, manifest=True),
            "metadata": observe(read_metadata, metadata_sha256),
        }

    def project(self):
        request = self.request
        prepared = request.prepared_inputs
        if prepared is None:
            return {name: unavailable("Prepared input digests are missing")
                    for name in ("source", "metadata", "dataset", "workspace_skill")}
        return {
            **self.source_snapshot(request.project_root, request.source_root, prepared.source_manifest,
                                   prepared.metadata_path, prepared.metadata_sha256),
            "dataset": observe(lambda: sha256(read_regular(prepared.dataset_path)), prepared.dataset_sha256),
            "workspace_skill": observe(lambda: file_manifest(request.skill_copy), request.skill_manifest,
                                       manifest=True),
        }

    def checkpoint(self, name, **data):
        value = {"run_id": self.run_id, "recorded_at": datetime.now(timezone.utc).isoformat(), **data}
        path = self.directory / f"integrity-{name}.json"
        try:
            self.paths[name] = self.publish(path, value)
        except OSError as error:
            self.errors[name] = f"Checkpoint write failed ({type(error).__name__}, errno={error.errno})"
            return False
        return True

    def begin(self):
        self.before = {name: unavailable("Initial observation was interrupted")
                       for name in ("source", "metadata", "dataset", "workspace_skill")}
        self.case = unavailable("Initial observation was interrupted")
        if not self.checkpoint(
            "start", pending={"status": UNKNOWN, "reason": "No terminal record yet. A hard stop, host failure, "
                              "or storage failure can prevent recording the exact cause."},
        ):
            return False
        self.before = self.project()
        prepared = self.request.prepared_inputs
        self.case = ({
            "input_sha256": prepared.input_sha256,
            "expected_sha256": prepared.expected_sha256,
            "stdin_sha256": sha256(self.request.prompt.encode("utf-8")),
        } if prepared else unavailable("Prepared test case digests are missing"))
        return self.checkpoint(
            "before", project=self.before, case=self.case,
            source_acquisition_sha256=self.request.source_hash,
        )

    def snapshot_workspace(self, workspace):
        return observe(lambda: file_manifest(workspace), self.workspace_manifest, manifest=True)

    def copied(self, workspace):
        self.staged = self.snapshot_workspace(workspace)
        return self.checkpoint("staged", workspace=self.staged, workspace_path=str(workspace))

    def before_launch(self, workspace):
        self.pre_launch = self.snapshot_workspace(workspace)
        self.pre_launch_project = self.project()
        return self.checkpoint("pre-launch", workspace=self.pre_launch, project=self.pre_launch_project)

    @contextmanager
    def before_cleanup(self, workspace):
        try:
            yield
        finally:
            if self.copy_started:
                self.pre_cleanup = self.snapshot_workspace(workspace)
            self.checkpoint("pre-cleanup", workspace=self.pre_cleanup)

    def finish(self, *, launch_attempted, execution_status, exit_code, termination, runtime_cleanup,
               runtime_cleanup_error, error, artifacts, output_errors, plan_check=None, termination_confirmed=None):
        after = self.project()
        phases = [self.before, after]
        if self.pre_launch_project is not None:
            phases.append(self.pre_launch_project)
        original = verdict([phase[name] for phase in phases for name in ("source", "metadata")])
        process_stable = not launch_attempted or termination_confirmed is True
        runtime_checks = [phase[name] for phase in phases for name in ("workspace_skill", "dataset")]
        runtime_checks += [self.staged, self.pre_launch, self.pre_cleanup]
        if plan_check and plan_check["status"] == "FAIL":
            runtime_checks.append(plan_check)
        runtime = verdict([*runtime_checks, {"status": "PASS" if process_stable else UNKNOWN}])
        evidence_gaps = [*self.errors.values(), *output_errors]
        observations = [(name, observed) for phase in phases for name, observed in phase.items()]
        observations += [("staged", self.staged), ("pre-launch", self.pre_launch), ("pre-cleanup", self.pre_cleanup)]
        for name, observed in observations:
            if observed["status"] == UNKNOWN or observed.get("observation") == UNKNOWN:
                evidence_gaps.append(f"{name}: {observed['reason']}")
        if self.case.get("status") == UNKNOWN:
            evidence_gaps.append(self.case["reason"])
        if not launch_attempted:
            evidence_gaps.append(f"Runtime launch was not attempted ({execution_status})")
        elif not {"stdout", "stderr"} <= artifacts.keys():
            evidence_gaps.append("Runtime stdout or stderr could not be preserved")
        if launch_attempted and exit_code is None:
            evidence_gaps.append(f"Child exit code was not observed ({execution_status})")
        if not process_stable:
            evidence_gaps.append("Process tree quiescence was not confirmed before Workspace verification")
        if runtime_cleanup == "failed":
            evidence_gaps.append("Workspace cleanup failed")
        result = {
            "original_integrity": original, "execution_integrity": runtime,
            "evidence_completeness": "BLOCKED" if evidence_gaps else "PASS",
            "evidence_gaps": list(dict.fromkeys(evidence_gaps)),
            "before": self.before, "after": after, "case": self.case, "staged": self.staged,
            "pre_launch": self.pre_launch, "pre_launch_project": self.pre_launch_project,
            "pre_cleanup": self.pre_cleanup, "checkpoints": dict(self.paths),
        }
        plan = {}
        if self.request.plan_ref is not None:
            plan = {"plan_ref": self.request.plan_ref.record(), "plan_check": plan_check}
            result.update(plan)
        if not self.checkpoint(
            "end", integrity=result, execution_status=execution_status, exit_code=exit_code,
            termination=termination, runtime_cleanup=runtime_cleanup, runtime_cleanup_error=runtime_cleanup_error,
            launch_attempted=launch_attempted, error=error, termination_confirmed=termination_confirmed,
            artifact_paths={key: value for key, value in artifacts.items() if key != "metadata"}, **plan,
        ):
            result["evidence_completeness"] = "BLOCKED"
            result["evidence_gaps"].append(self.errors["end"])
        else:
            result["checkpoints"]["end"] = self.paths["end"]
        return result
