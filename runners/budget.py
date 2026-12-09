"""Monotonic launch limits for Runtime QA."""

from dataclasses import asdict, dataclass
import time


@dataclass(frozen=True)
class Limits:
    preflight_seconds: int = 60
    version_seconds: int = 10
    model_seconds: int = 180
    batch_seconds: int = 1800
    cleanup_seconds: int = 15
    max_cases: int = 20
    max_launches: int = 40

    @classmethod
    def load(cls, raw):
        if not isinstance(raw, dict) or any(
            name not in asdict(cls()) or type(value) is not int or value <= 0
            for name, value in raw.items()
        ):
            raise ValueError("budget must contain known positive integer limits")
        return cls(**raw)


class Exhausted(ValueError):
    def __init__(self, stage):
        self.stage = stage
        super().__init__(f"BUDGET_EXHAUSTED: {stage}")


def remaining(deadline, cap, stage):
    seconds = cap if deadline is None else min(cap, deadline - time.monotonic())
    if seconds <= 0:
        raise Exhausted(stage)
    return seconds
