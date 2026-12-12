"""Durable progress and spending records for one scheduled occurrence."""

from datetime import datetime, timedelta, timezone
import os
import time
import uuid

from . import batch, codex_runner as runner
from .budget import Spending
from .contracts import runtime_digest, strict_json
from .integrity import UNKNOWN, json_sha256, read_regular, sha256
from .recovery import LaunchBlocked


def read(path):
    return strict_json(read_regular(path))


def write(path, value):
    # A unique staging filename lets later revisions proceed after a hard stop
    # during publication. An unpublished staging file is never a checkpoint.
    runner.publish_run_json(path, value, os.environ.get("CODEX_API_KEY"), unique_pending=True)


def binding(requests):
    base = requests[0]
    return json_sha256({
        "plan": base.plan_ref.record(),
        "artifact_root": str(base.artifact_root),
        "runtime_config": sha256(read_regular(base.project_root / "config/qa-config.yaml")),
        "telemetry": os.environ.get("PLUGIN_QA_CAPTURE_TELEMETRY") == "1",
        "codex_home": os.environ.get("PLUGIN_QA_WINDOWS_CODEX_HOME"),
        "datasets": [
            [request.test_id, request.prepared_inputs.input_sha256, request.prepared_inputs.expected_sha256,
             request.prepared_inputs.dataset_sha256, runtime_digest(request)] for request in requests
        ],
    })


class Journal:
    def __init__(self, directory, batch_id, requests, spending, *, session_window=False):
        self.directory = directory
        self.batch_id = batch_id
        self.metadata = requests[0].artifact_root / "metadata"
        self.limits = requests[0].limits
        self.budget = Spending(spending, self)
        self.revision = self.metadata / f"revision-{uuid.uuid4().hex}"
        self.revision.mkdir(parents=True)
        start = directory / "job-start.json"
        if not start.exists():
            write(start, {"batch_id": batch_id, "started_epoch": time.time()})
        self.started_epoch = read(start)["started_epoch"]
        self.session_clock = time.monotonic()
        elapsed = max(0, time.time() - self.started_epoch)
        # A backwards wall clock must not give a resumed job more time than
        # its most recent durable elapsed-time checkpoint.
        for path in directory.glob("*-clock.json"):
            elapsed = max(elapsed, read(path)["elapsed_seconds"])
        self.prior_elapsed = elapsed
        self.deadline = self.session_clock + self.limits.batch_seconds - self.limits.cleanup_seconds
        if not session_window:
            self.deadline -= elapsed
        self.checkpoint_clock()

    def time_summary(self):
        return {"started_at": datetime.fromtimestamp(self.started_epoch, timezone.utc).isoformat(),
                "elapsed_seconds": self.prior_elapsed + time.monotonic() - self.session_clock,
                "remaining_work_seconds": max(0, self.deadline - time.monotonic()),
                "cleanup_seconds": self.limits.cleanup_seconds}

    def checkpoint_clock(self):
        write(self.directory / f"{self.revision.name}-clock.json", self.time_summary())

    def begin_preflight(self):
        write(self.directory / f"{self.revision.name}-preflight-start.json", {"revision": self.revision.name})

    def end_preflight(self):
        write(self.directory / f"{self.revision.name}-preflight-end.json", {"revision": self.revision.name})

    def load_case(self, test_id):
        path = self.directory / f"case-{test_id}.json"
        return read(path) if path.exists() else None

    def save_case(self, case):
        write(self.directory / f"case-{case['test_id']}.json", case)
        self.checkpoint_clock()

    def start_call(self, kind, run_id, **details):
        write(self.directory / f"{kind}-{run_id}-start.json",
              {"kind": kind, "run_id": run_id, "revision": self.revision.name, **details})
        self.checkpoint_clock()

    def receipt(self, kind, run_id):
        path = self.directory / f"{kind}-{run_id}-receipt.json"
        return read(path) if path.exists() else None

    def finish_call(self, kind, run_id, **receipt):
        write(self.directory / f"{kind}-{run_id}-receipt.json", receipt)
        self.checkpoint_clock()

    def judge_replacement_approved(self, slot, input_hash):
        """Recognize one explicitly approved replacement for a start with no receipt."""
        marker = self.directory / f"judge-{slot}-recovery.json"
        if not marker.is_file() or self.receipt("judge", slot) is not None:
            return False
        start_path = self.directory / f"judge-{slot}-start.json"
        start, recovery = read(start_path), read(marker)
        census = recovery["windows_worker_census"]
        started = datetime.fromisoformat(census["original_start_written_utc"])
        observed = datetime.fromisoformat(census["observed_utc"])
        # A surviving Windows worker must be visible under its Python executable.
        # Include time for the approved 60-second worker limit and termination wait.
        cutoff = started + timedelta(seconds=120)
        if not (recovery["approval"] == "one_replacement" and recovery["original_slot_id"] == slot
                and start["run_id"] == start["slot_id"] == slot and start["input_sha256"] == input_hash
                and census["source"] == "Win32_Process" and census["process_count"] > 0
                and census["original_start_sha256"] == sha256(read_regular(start_path))
                and abs(start_path.stat().st_mtime - started.timestamp()) < 1
                and observed > cutoff and all(process["command_line_observed"] is True
                and datetime.fromisoformat(process["created_utc"]) > cutoff
                for process in census["python_processes"])):
            raise LaunchBlocked(f"Judge recovery approval or worker census is invalid for {slot}")
        return True

    def calls(self):
        for path in sorted(self.directory.glob("*-start.json")):
            if path.name.startswith(("runtime-", "judge-")):
                start = read(path)
                yield start, self.receipt(start["kind"], start["run_id"])

    def charged_calls(self):
        for start, receipt in self.calls():
            if receipt is None or receipt["request_state"] != "not_started":
                yield {**(receipt or {}), "kind": start["kind"]}

    def runtime_launches(self):
        return sum(start["kind"] == "runtime" and
                   (receipt is None or receipt["attempt"]["launch_attempted"] is not False)
                   for start, receipt in self.calls())

    def begin_runtime(self, request):
        self.start_call("runtime", request.reserved_run_id, test_id=request.test_id, attempt=request.attempt,
                        first_run_id=request.first_run_id or request.reserved_run_id,
                        previous_run_id=request.previous_run_id)

    @staticmethod
    def runtime_state(attempt):
        if attempt["launch_attempted"] is False or attempt["process_started"] is False:
            return "not_started"
        if attempt["termination_confirmed"] is True and attempt["turn_completed"]:
            return "processed"
        return "unknown"

    @classmethod
    def unresolved_runtime(cls, attempt):
        return cls.runtime_state(attempt) == "unknown"

    def save_runtime(self, start, attempt):
        run_id = start["run_id"]
        attempt.update(first_run_id=start["first_run_id"], previous_run_id=start["previous_run_id"])
        self.finish_call("runtime", run_id, attempt=attempt, request_state=self.runtime_state(attempt),
                         usage=attempt["token_usage"], cost_microusd=attempt["cost_microusd"])

    def end_runtime(self, request, attempt):
        start = read(self.directory / f"runtime-{request.reserved_run_id}-start.json")
        self.save_runtime(start, attempt)

    def runtime_attempts(self, test_id):
        return [receipt["attempt"] for start, receipt in sorted(
            self.calls(), key=lambda call: call[0].get("attempt", 0)
        ) if start["kind"] == "runtime" and start["test_id"] == test_id and receipt is not None]

    def verify_recovery(self, *, isolate_requests=False):
        quarantined = {}
        for path in self.directory.glob("*-preflight-start.json"):
            end = path.with_name(path.name.replace("-preflight-start", "-preflight-end"))
            if not end.exists():
                raise LaunchBlocked(f"Preflight child termination unconfirmed; see {path}")
        for start, receipt in self.calls():
            run_id = start["run_id"]
            if start["kind"] == "runtime":
                path = self.metadata / run_id / "run_metadata.json"
                if receipt is None and path.is_file():
                    observed = read(path)
                    if (observed["run_id"], observed["batch_id"], observed["test_id"], observed["attempt"]) != (
                        run_id, self.batch_id, start["test_id"], start["attempt"],
                    ):
                        raise LaunchBlocked(f"Runtime evidence identity mismatch; see {path}")
                    outcome = runner.RunResult(run_id, observed["execution_status"], path,
                                               observed["qa_evaluation"]["verdict"])
                    self.save_runtime(start, batch.evidence(outcome))
                    receipt = self.receipt("runtime", run_id)
                if receipt is None or receipt["attempt"]["termination_confirmed"] is False:
                    raise LaunchBlocked(f"Runtime child termination unconfirmed; see {path.parent} and {self.directory}")
                if receipt["attempt"]["launch_attempted"] is True:
                    proof = path.with_name("integrity-process-exit.json")
                    try:
                        exit_record = read(proof)
                        if exit_record["run_id"] != run_id or exit_record["termination_confirmed"] is not True:
                            raise ValueError("Child exit is unconfirmed")
                    except (OSError, ValueError, KeyError, TypeError) as error:
                        raise LaunchBlocked(f"Runtime child termination unconfirmed; see {proof}") from error
            if receipt is None or receipt["request_state"] == "unknown":
                if (isolate_requests and receipt is None and start["kind"] == "judge"
                        and self.judge_replacement_approved(run_id, start["input_sha256"])):
                    continue
                if isolate_requests and receipt is not None and start["kind"] == "runtime":
                    quarantined[start["test_id"]] = run_id
                    continue
                if isolate_requests and receipt is not None and receipt.get("worker_terminated") is True:
                    continue
                raise LaunchBlocked(f"Model request outcome unconfirmed for {start['kind']} {run_id}; see {self.directory}")
        return quarantined
