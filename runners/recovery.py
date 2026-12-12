"""Serialize launches and keep an append-only record of unresolved executions."""

from contextlib import contextmanager
import json
import os

from .integrity import read_regular


class LaunchBlocked(ValueError):
    pass


@contextmanager
def execution_lock(path):
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise LaunchBlocked(f"Another QA process holds {path.name}") from error
        yield


@contextmanager
def launch_gate(directory):
    # The OS releases the lock on process exit. Reservations survive it.
    with execution_lock(directory / "launch.lock"):
        for marker in directory.glob("*/launch-reservation.json"):
            try:
                record = json.loads(read_regular(marker.with_name("integrity-process-exit.json")))
                if record["run_id"] == marker.parent.name and record["termination_confirmed"] is True:
                    continue
            except (OSError, ValueError, TypeError, KeyError):
                pass
            raise LaunchBlocked(f"Termination unconfirmed for run {marker.parent.name}")
        yield
