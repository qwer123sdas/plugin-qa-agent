"""Monotonic launch limits for Runtime QA."""

from dataclasses import asdict, dataclass
import time

from .integrity import UNKNOWN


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
        self.code = "BUDGET_EXHAUSTED"
        super().__init__(f"BUDGET_EXHAUSTED: {stage}")


def remaining(deadline, cap, stage):
    seconds = cap if deadline is None else min(cap, deadline - time.monotonic())
    if seconds <= 0:
        raise Exhausted(stage)
    return seconds


@dataclass(frozen=True)
class SpendingLimits:
    mode: str = "strict"
    max_tokens: int | None = None
    max_cost_microusd: int | None = None

    @classmethod
    def load(cls, raw):
        if not isinstance(raw, dict) or set(raw) - set(asdict(cls())):
            raise ValueError("Invalid scheduled spending settings")
        result = cls(**raw)
        if result.mode not in ("strict", "observed") or any(
            value is not None and (type(value) is not int or value <= 0)
            for value in (result.max_tokens, result.max_cost_microusd)
        ):
            raise ValueError("Spending mode must be strict or observed with positive integer limits")
        return result


def total_tokens(usage):
    if isinstance(usage, dict):
        if type(usage.get("total_tokens")) is int and usage["total_tokens"] >= 0:
            return usage["total_tokens"]
        fields = [usage.get(name) for name in ("input_tokens", "output_tokens")]
        if all(type(value) is int and value >= 0 for value in fields):
            return sum(fields)
    return UNKNOWN


class Spending:
    def __init__(self, limits, journal):
        self.limits = limits
        self.journal = journal

    def summary(self):
        usage = list(self.journal.charged_calls())
        report = {"limits": asdict(self.limits),
                  "time": self.journal.time_summary(),
                  "provider_upper_bounds": {"runtime": UNKNOWN, "judge": UNKNOWN},
                  "uncertain_calls": sum(row.get("request_state", "unknown") == "unknown" for row in usage),
                  "calls": dict.fromkeys(("runtime", "judge"), 0)}
        for row in usage:
            report["calls"][row["kind"]] = report["calls"].get(row["kind"], 0) + 1
        exhausted = []
        for name, values, limit in (
            ("tokens", [total_tokens(row.get("usage")) for row in usage], self.limits.max_tokens),
            ("cost_microusd", [row.get("cost_microusd", UNKNOWN) for row in usage], self.limits.max_cost_microusd),
        ):
            known = [value for value in values if type(value) is int and value >= 0]
            observed = sum(known)
            unknown = len(values) - len(known)
            report[name] = {"observed": observed if known else UNKNOWN, "unknown_calls": unknown,
                            "remaining": (max(0, limit - observed) if limit is not None and not unknown else UNKNOWN)}
            if limit is not None and observed >= limit:
                exhausted.append(name)
            report[name]["exceeded"] = bool(limit is not None and observed > limit)
        if report["time"]["remaining_work_seconds"] <= 0:
            exhausted.append("batch_time")
        report["exhausted"] = exhausted
        return report

    def admit(self, kind):
        remaining(self.journal.deadline, self.journal.limits.model_seconds, "batch_time")
        report = self.summary()
        for name, limit in (("tokens", self.limits.max_tokens), ("cost_microusd", self.limits.max_cost_microusd)):
            if limit is None:
                continue
            if name in report["exhausted"]:
                raise Exhausted(name)
            if self.limits.mode == "strict":
                raise Exhausted(f"{kind}_{name}_precall_bound_unavailable")
            if report[name]["unknown_calls"]:
                raise Exhausted(f"{name}_usage_unobservable")
            if name == "cost_microusd":
                raise Exhausted(f"{kind}_price_unobservable")
