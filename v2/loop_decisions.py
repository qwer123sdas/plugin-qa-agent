"""Policies applied to independently verified results before a loop advances."""

from dataclasses import dataclass

from runners.integrity import json_sha256

from v2.contracts import require


@dataclass(frozen=True)
class RepairAssessment:
    required_failures: frozenset[tuple[str, str, str]]
    candidate_sha256: str
    comparable: bool
    new_blocker: bool
    quality_decline: bool
    verified_cases: frozenset[str]
    improvement_observed: bool = True


def repair_progress(previous, previous_sets, assessment):
    current = assessment.required_failures
    if not assessment.comparable:
        return "COMPARISON_UNRESOLVED"
    if assessment.new_blocker or assessment.quality_decline or not current <= previous:
        return "NEW_FAILURE_BLOCKER_OR_QUALITY_DECLINE"
    if json_sha256(sorted(current)) in previous_sets:
        return "REPEATED_FAILURE"
    if not assessment.improvement_observed or not current < previous:
        return "NO_IMPROVEMENT"
    return None


def unresolved_disagreements(votes):
    """Compare complete, previously validated votes of one response and profile."""
    if len(votes) < 2:
        return {}
    first = votes[0]
    ids = {row["assertion_id"] for row in first["rows"]}
    require(len({vote["thread_id"] for vote in votes}) == len(votes), "BINDING_CHANGED")
    by_id = {ident: set() for ident in ids}
    for vote in votes:
        require(all(vote[k] == first[k] for k in ("plan_ref", "test_id", "run_id", "judge_profile_ref", "response")),
                "BINDING_CHANGED")
        require({row["assertion_id"] for row in vote["rows"]} == ids, "BINDING_CHANGED")
        for row in vote["rows"]:
            by_id[row["assertion_id"]].add(row["verdict"])
    return {key: sorted(values) for key, values in by_id.items() if len(values) > 1 or "INCONCLUSIVE" in values}
