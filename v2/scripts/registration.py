"""Trusted V2 registration verifier backed by V1's read-only inventory script."""

from datetime import datetime, timezone
import json

import yaml

from runners.registration import register_package

from v2.contracts import require
from v2.definitions import UniqueLoader


def verify_registration(request, _submission, _attempts, artifacts):
    # No host proposal is used as authority for source configuration or inventory.
    from v2.core import VerifiedOutcome

    inputs = request["inputs"]
    config_ref, metadata_ref, source_ref = (inputs[name] for name in ("target_config_ref", "source_metadata_ref", "source_ref"))
    root_id = config_ref["root_id"]
    require(root_id == metadata_ref["root_id"] != "v2-artifacts", "REFERENCE_MISMATCH")
    target = yaml.load(artifacts.read(config_ref).decode("utf-8"), Loader=UniqueLoader)
    require(isinstance(target, dict) and target.get("source_metadata") == metadata_ref["path"], "REFERENCE_MISMATCH")
    source = artifacts.read_json(source_ref)
    require(isinstance(source, dict) and set(source) == {"path", "manifest_sha256"}
            and target.get("original_source") == source["path"], "REFERENCE_MISMATCH")
    artifacts.read(metadata_ref)
    package = register_package(artifacts.roots[root_id], request["scope"]["target_id"], target, inputs.get("release_id"))
    require(package.metadata_sha256 == metadata_ref["sha256"] and package.inventory["manifest_sha256"] == source["manifest_sha256"],
            "EVIDENCE_CHANGED")
    data = json.dumps(package.inventory, sort_keys=True, ensure_ascii=True).encode("utf-8")
    ref = artifacts.capture("registration", data)
    result = {key: request[key] for key in ("schema_version", "task_id", "command_id", "command_revision", "binding_sha256")}
    result.update(revision=1, status="COMPLETED", recorded_at=datetime.now(timezone.utc).isoformat(),
                  decision={"code": "REGISTERED"}, outputs={"registration_ref": ref}, evidence_refs=[ref],
                  attempt_refs=[], child_task_ids=[], usage={"tokens": 0, "cost_microusd": 0})
    return VerifiedOutcome("REGISTERED", result, frozenset({"verified_registration"}))
