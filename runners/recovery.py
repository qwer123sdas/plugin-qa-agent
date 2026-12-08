"""Serialize launches and keep an append-only record of unresolved executions."""

from contextlib import contextmanager
import json
import os

from .integrity import read_regular


class LaunchBlocked(ValueError):
    pass


@contextmanager
def launch_gate(directory):
    # The OS releases this byte-range lock if the orchestrator is killed. The
    # reservation survives and still blocks launches until there is exit proof.
    with (directory / "launch.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise LaunchBlocked("Another QA launch holds the runtime gate") from error
        for marker in directory.glob("*/launch-reservation.json"):
            try:
                record = json.loads(read_regular(marker.with_name("integrity-process-exit.json")))
                if record["run_id"] == marker.parent.name and record["termination_confirmed"] is True:
                    continue
            except (OSError, ValueError, TypeError, KeyError):
                pass
            raise LaunchBlocked(f"Termination unconfirmed for run {marker.parent.name}")
        yield
