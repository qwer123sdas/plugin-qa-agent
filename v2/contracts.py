"""V2 record validation, reusing the frozen JSON and path primitives."""

from datetime import datetime, timezone
import re

from runners.contracts import ContractError, require_fields, version
from runners.integrity import json_sha256, relative_parts


REQUEST_FIELDS = {
    "schema_version", "task_id", "command_id", "command_revision", "scope", "inputs",
    "bindings", "approval_refs", "limits", "requested_at", "binding_sha256",
}
REQUEST_OPTIONAL = {"parent_task_id", "workflow_id"}
BINDINGS = {
    "plan_ref", "execution_contract_ref", "source_manifest_sha256", "candidate_manifest_sha256",
    "runtime_profile_ref", "judge_profile_ref", "proposal_profile_ref", "policy_ref", "skill_refs",
}
LIMITS = {
    "max_elapsed_seconds": "positive", "max_runtime_launches": "nonnegative",
    "max_judge_attempts": "nonnegative", "max_repair_iterations": "nonnegative",
    "max_tokens": "positive", "max_cost_microusd": "positive", "spending_mode": ["strict", "observed"],
}
TASK_STATES = {"READY", "RUNNING", "WAITING", "BLOCKED", "INTERRUPTED", "FAILED", "COMPLETED"}
VERDICTS = {"PASS", "FAIL", "BLOCKED", "INCONCLUSIVE", "ERROR", "SKIPPED"}
PRIMITIVES = {"id", "ids", "ref", "refs", "timestamp", "positive", "nonnegative"}
TASK_ID = re.compile(r"task-[0-9a-f]{32}")
DIGEST = re.compile(r"[0-9a-f]{64}")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")


def require(condition, code="INVALID_FIELDS", detail="Record does not match the V2 contract"):
    if not condition:
        raise ContractError(code, detail)


def timestamp(value):
    require(isinstance(value, str) and bool(re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)", value
    )), detail="Expected an RFC 3339 timestamp")
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except ValueError:
        raise ContractError("INVALID_FIELDS", "Invalid timestamp") from None


def artifact_ref(value):
    require_fields(value, ("root_id", "path", "kind", "sha256", "size_bytes"))
    check_type(value["root_id"], "id")
    check_type(value["kind"], "id")
    require(isinstance(value["sha256"], str) and bool(DIGEST.fullmatch(value["sha256"])))
    check_type(value["size_bytes"], "nonnegative")
    relative_parts(value["path"])
    return value


def check_type(value, rule):
    if isinstance(rule, list):
        require(isinstance(value, str) and value in rule)
    elif rule in {"positive", "nonnegative"}:
        require(type(value) is int and value >= (1 if rule == "positive" else 0))
    elif rule == "id":
        require(isinstance(value, str) and bool(ID.fullmatch(value)))
    elif rule == "timestamp":
        timestamp(value)
    elif rule == "ref":
        artifact_ref(value)
    elif rule in {"ids", "refs"}:
        require(isinstance(value, list))
        for item in value:
            check_type(item, rule[:-1])
        if rule == "ids":
            require(len(value) == len(set(value)))
    else:
        raise ContractError("INVALID_SCHEMA", "Unknown field type")


def typed_fields(value, required, optional=None):
    optional = optional or {}
    require_fields(value, required, optional)
    rules = required | optional
    for name, item in value.items():
        check_type(item, rules[name])


def binding_hash(request, *, for_approval=False):
    excluded = {"task_id", "requested_at", "binding_sha256"}
    if for_approval:
        excluded.add("approval_refs")
    return json_sha256({key: value for key, value in request.items() if key not in excluded})


def validate_request(request, registry):
    require_fields(request, REQUEST_FIELDS, REQUEST_OPTIONAL)
    version(request["schema_version"])
    require(isinstance(request["task_id"], str) and bool(TASK_ID.fullmatch(request["task_id"])))
    command = registry.command(request["command_id"], request["command_revision"])
    typed_fields(request["scope"], {"qa_scope": ["codex_runtime"], "target_id": "id"})
    for key in REQUEST_OPTIONAL & request.keys():
        check_type(request[key], "id")
    timestamp(request["requested_at"])
    typed_fields(request["limits"], {}, LIMITS)
    bindings = request["bindings"]
    require_fields(bindings, (), BINDINGS)
    for key, value in bindings.items():
        if key.endswith("sha256"):
            require(isinstance(value, str) and bool(DIGEST.fullmatch(value)))
        else:
            check_type(value, "refs" if key == "skill_refs" else "ref")
    if command.get("skill"):
        require(bool(bindings.get("skill_refs")) and all(ref["kind"] == "skill" for ref in bindings["skill_refs"]),
                "PRECONDITION_FAILED", "This command requires a bound Skill revision")
    check_type(request["approval_refs"], "refs")
    require(not command.get("approval") or request["approval_refs"], "APPROVAL_REQUIRED")
    inputs = request["inputs"]
    typed_fields(inputs, command["inputs"], command.get("optional"))
    if "one_of" in command:
        require(len(inputs.keys() & set(command["one_of"])) == 1)
    if variants := command.get("variants"):
        selected = set(variants["require"][inputs[variants["field"]]])
        require(selected <= inputs.keys())
        if variants.get("exclusive"):
            require(inputs.keys() <= command["inputs"].keys() | selected)
    require(request["binding_sha256"] == binding_hash(request), "BINDING_CHANGED")
    return command


def validate_result(result, request, command):
    required = ("schema_version", "task_id", "command_id", "command_revision", "binding_sha256",
                "revision", "recorded_at", "status", "decision", "outputs", "evidence_refs",
                "attempt_refs", "child_task_ids", "usage")
    optional = ("started_at", "verdict", "checkpoint_ref", "failure", "host_observation", "next_command_candidates")
    require_fields(result, required, optional)
    version(result["schema_version"])
    require(all(type(result[key]) is type(request[key]) and result[key] == request[key]
                for key in ("task_id", "command_id", "command_revision", "binding_sha256")), "BINDING_CHANGED")
    check_type(result["revision"], "positive")
    recorded_at = timestamp(result["recorded_at"])
    if "started_at" in result:
        require(timestamp(result["started_at"]) <= recorded_at)
    status = result["status"]
    require(isinstance(status, str) and status in TASK_STATES)
    if "verdict" in result:
        require(isinstance(result["verdict"], str) and result["verdict"] in VERDICTS)
    require_fields(result["decision"], ("code",), ("reason", "evidence_refs"))
    check_type(result["decision"]["code"], "id")
    if "reason" in result["decision"]:
        require(isinstance(result["decision"]["reason"], str))
    check_type(result["decision"].get("evidence_refs", []), "refs")
    if "failure" in result:
        typed_fields(result["failure"], {"code": "id", "stage": "id", "retry": "id"}, {"evidence_refs": "refs"})
    if result.get("verdict") in {"FAIL", "BLOCKED", "INCONCLUSIVE", "ERROR"}:
        require(bool(result["decision"].get("reason", "").strip()) or bool(result["decision"].get("evidence_refs"))
                or "failure" in result, detail="A nonpassing verdict requires its cause or decisive evidence")
    if status in {"BLOCKED", "FAILED", "INTERRUPTED"}:
        require("failure" in result and ("checkpoint_ref" in result or result["evidence_refs"]))
    if status == "WAITING":
        require("checkpoint_ref" in result or result["evidence_refs"])
    fields = command["outputs"]
    typed_fields(result["outputs"], fields if status == "COMPLETED" else {}, fields)
    for key in ("evidence_refs", "attempt_refs"):
        check_type(result[key], "refs")
    check_type(result["child_task_ids"], "ids")
    if "checkpoint_ref" in result:
        artifact_ref(result["checkpoint_ref"])
    typed_fields(result.get("host_observation", {}), {}, {"client": "id", "version": "id", "model": "id"})
    if "next_command_candidates" in result:
        candidates = result["next_command_candidates"]
        require(isinstance(candidates, list))
        for candidate in candidates:
            typed_fields(candidate, {"command_id": "id", "node": "id", "admission": ["requires_validation"]})
    validate_usage(result["usage"])


def validate_usage(usage):
    require_fields(usage, ("tokens", "cost_microusd"), ("elapsed_seconds", "starts"))
    for value in usage.values():
        require(value == "NOT_OBSERVABLE" or type(value) is int and value >= 0)
