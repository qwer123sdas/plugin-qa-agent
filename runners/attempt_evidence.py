"""Link the existing runtime artifacts using the versioned evidence contract."""

from dataclasses import asdict, replace
from datetime import datetime, timezone
import os
import sys

from .contracts import ContractError, SCHEMA_VERSION
from .historical import EvidenceRef
from .integrity import UNKNOWN, json_sha256


REQUIRED_REFS = ("stdout", "stderr", "events", "response", "telemetry", "profile", "launch_reservation",
                 "integrity_start", "integrity_before", "integrity_staged", "integrity_pre-launch",
                 "integrity_process-exit", "integrity_pre-cleanup", "integrity_end")


def locations(run_id, batch_id, *, attempt_preflight=False):
    run_dir = f"metadata/{run_id}"
    traces = f"traces/{run_id}"
    refs = {
        "stdout": f"{traces}/stdout.log", "stderr": f"{traces}/stderr.log",
        "events": f"{traces}/trace.jsonl", "response": f"responses/{run_id}/response.md",
        "telemetry": f"{traces}/telemetry.json", "profile": f"{run_dir}/run-profile.json",
        "evidence_start": f"{run_dir}/evidence-start.json",
        "launch_reservation": f"{run_dir}/launch-reservation.json",
        **{f"integrity_{name}": f"{run_dir}/integrity-{name}.json"
           for name in ("start", "before", "staged", "pre-launch", "process-exit", "pre-cleanup", "end")},
    }
    if attempt_preflight:
        refs["preflight"] = f"{run_dir}/preflight.json"
    elif batch_id:
        refs["preflight"] = f"metadata/{batch_id}/preflight.json"
    return refs


def profile(request, run_id, telemetry_enabled):
    settings = {
        "platform": sys.platform, "runtime_engine": "codex-cli",
        "cli_version_required": request.verified_version, "sandbox": request.sandbox_mode,
        "windows_sandbox": request.windows_profile if os.name == "nt" else "NOT_APPLICABLE",
        "approval_policy": "never", "isolated_workspace": True, "ephemeral": True,
        "plugins_enabled": False, "hooks_enabled": False, "bundled_skills_enabled": False,
        "user_config_loaded": False, "account_apps_exposure": UNKNOWN, "network_enabled": False,
        "skill_name": request.skill_name, "invocation": request.invocation_mode,
        "injection_evidence_required": True, "telemetry_requested": telemetry_enabled,
        "requested_model": UNKNOWN, "timeout_seconds": request.timeout_seconds,
        "required_tools": request.required_tools, "optional_tools": request.optional_tools,
        "forbidden_tools": request.forbidden_tools, "budget": asdict(request.limits),
        "required_platform": request.required_platform, "network_required": request.network_required,
        "required_env": request.required_env, "max_attempts": request.max_attempts, "retry_on": request.retry_on,
    }
    return {
        "schema_version": SCHEMA_VERSION, "run_id": run_id, "target_id": request.target_id,
        "test_id": request.test_id, "batch_id": request.batch_id, "attempt": request.attempt,
        "first_run_id": request.first_run_id or run_id, "previous_run_id": request.previous_run_id,
        "plan_ref": request.plan_ref.record() if request.plan_ref else UNKNOWN,
        "settings_sha256": json_sha256(settings), "settings": settings,
    }


def index(request, run_id, *, result, checks, integrity, trace_errors=(), partial_streams=False,
          saved_artifacts=None):
    root = request.artifact_root
    observed_at = datetime.now(timezone.utc).isoformat()
    refs = {}
    for kind, path in locations(run_id, request.batch_id,
                                attempt_preflight=request.preflight_path is not None).items():
        partial = ((saved_artifacts is not None and kind in {"stdout", "stderr", "events", "response", "telemetry"}
                    and kind not in saved_artifacts)
                   or (kind in {"stdout", "stderr", "events"} and partial_streams)
                   or (kind in {"stdout", "events"} and bool(trace_errors)))
        try:
            ref, _ = EvidenceRef.capture(root, run_id, kind, path, optional=True, partial=partial)
        except ContractError:
            refs[kind] = {"schema_version": SCHEMA_VERSION, "run_id": run_id, "kind": kind, "path": path,
                          "sha256": UNKNOWN, "size_bytes": UNKNOWN, "collection_status": "missing",
                          "verification_status": "BLOCKED", "collected_at": observed_at, "collector_version": "1"}
            continue
        refs[kind] = asdict(replace(ref, collected_at=observed_at, collector_version="1"))
        refs[kind]["verification_status"] = (
            "PASS" if ref.collection_status == "present" else
            "INCONCLUSIVE" if ref.collection_status == "partial" else UNKNOWN
        )
    states = {refs[key]["collection_status"] for key in REQUIRED_REFS}
    collected = "BLOCKED" if "missing" in states else "INCONCLUSIVE" if "partial" in states else "PASS"
    return {
        "schema_version": SCHEMA_VERSION, "run_id": run_id, "batch_id": request.batch_id,
        "attempt": request.attempt, "first_run_id": request.first_run_id or run_id,
        "previous_run_id": request.previous_run_id, "result": result,
        "collection_status": collected, "refs": refs, "integrity": integrity,
        "skill_discovery": {"status": request.skill_discovery, "evidence": "preflight" if request.batch_id else None,
                            "staging_status": checks.get("skill_staging", UNKNOWN),
                            "staging_evidence": "integrity_pre-launch"},
        "skill_injection": {"status": checks.get("skill_injection", UNKNOWN), "evidence": "telemetry"},
        "final_response": {"status": checks.get("final_response", UNKNOWN), "evidence": ["response", "events"]},
        "trace_errors": list(trace_errors),
    }
