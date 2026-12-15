"""Synthetic verifier used only to exercise the deterministic V2 controller."""

from v2.core import VerifiedOutcome


WHEN = "2026-12-15T10:00:00Z"


def accepted(event, output_key, *, verdict=None, facts=(), status="COMPLETED"):
    def verify(request, submission, attempts, artifacts):
        # The test harness fixes every outcome; proposal text has no authority.
        ref = artifacts.capture(output_key.removesuffix("_ref"), b"synthetic verification fixture")
        result = {key: request[key] for key in ("schema_version", "task_id", "command_id", "command_revision", "binding_sha256")}
        result.update(revision=1, recorded_at=WHEN, status=status, decision={"code": event}, outputs={output_key: ref},
                      evidence_refs=[ref], attempt_refs=[], child_task_ids=[], usage={"tokens": 0, "cost_microusd": 0})
        if verdict:
            result["verdict"] = verdict
        return VerifiedOutcome(event, result, frozenset(facts))

    return verify
