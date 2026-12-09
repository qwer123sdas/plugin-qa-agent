"""Read preserved runtime artifacts without replaying commands or rewriting evidence."""

from dataclasses import asdict, dataclass
from pathlib import Path

from . import qa_evidence
from .contracts import (
    AXIS_STATUSES, SCHEMA_VERSION, Axis, ContractError, identifier, read_relative, strict_json, version,
)
from .integrity import UNKNOWN, sha256


@dataclass(frozen=True)
class EvidenceRef:
    schema_version: int
    run_id: str
    kind: str
    path: str
    sha256: str
    size_bytes: int | str
    collection_status: str
    collected_at: str = UNKNOWN
    collector_version: str = UNKNOWN
    byte_range: tuple[int, int] | None = None

    @classmethod
    def capture(cls, root, run_id, kind, path, *, optional=False, partial=False):
        identifier(run_id)
        identifier(kind)
        try:
            data = read_relative(root, path)
        except ContractError as error:
            if not optional or not isinstance(error.__cause__, FileNotFoundError):
                raise
            return cls(SCHEMA_VERSION, run_id, kind, path, UNKNOWN, UNKNOWN, "missing"), None
        return cls(SCHEMA_VERSION, run_id, kind, path, sha256(data), len(data),
                   "partial" if partial else "present"), data

    def resolve(self, root):
        version(self.schema_version)
        identifier(self.run_id)
        identifier(self.kind)
        if self.collection_status == "missing":
            if (self.sha256, self.size_bytes, self.byte_range) != (UNKNOWN, UNKNOWN, None):
                raise ContractError("INVALID_EVIDENCE", "Missing evidence must have unknown hash and size")
            return None
        if self.collection_status not in ("present", "partial"):
            raise ContractError("INVALID_EVIDENCE", "Unsupported collection state")
        data = read_relative(root, self.path)
        if type(self.size_bytes) is not int or (sha256(data), len(data)) != (self.sha256, self.size_bytes):
            raise ContractError("EVIDENCE_CHANGED", "Referenced artifact hash or length differs")
        if self.byte_range is None:
            return data
        if (not isinstance(self.byte_range, (tuple, list)) or len(self.byte_range) != 2
                or any(type(value) is not int for value in self.byte_range)):
            raise ContractError("BROKEN_REFERENCE", "Invalid evidence byte range")
        start, end = self.byte_range
        if not 0 <= start < end <= len(data):
            raise ContractError("BROKEN_REFERENCE", "Evidence byte range does not exist")
        return data[start:end]


def mapping(value):
    if not isinstance(value, dict):
        raise ContractError("INVALID_RECORD", "Expected a JSON object")
    return value


def axes(checks, integrity):
    values = {}
    for axis in Axis:
        source = integrity if axis in (Axis.ORIGINAL, Axis.EXECUTION, Axis.EVIDENCE) else checks
        observed = source.get(axis, UNKNOWN)
        if axis in (Axis.REQUIRED_TOOLS, Axis.OPTIONAL_TOOLS, Axis.FORBIDDEN_TOOLS) and isinstance(observed, dict):
            values[axis] = {tool: status if isinstance(status, str) and status in AXIS_STATUSES else UNKNOWN
                            for tool, status in observed.items()}
        else:
            values[axis] = observed if isinstance(observed, str) and observed in AXIS_STATUSES else UNKNOWN
    return values


def observed(record, fields):
    return {field: record[field] if record.get(field) is not None else UNKNOWN for field in fields}


def read_run_record(record):
    """Project known fields from run_metadata.json or terminal integrity records."""
    record = mapping(record)
    if "schema_version" in record:
        version(record["schema_version"])
    if "run_id" in record:
        identifier(record["run_id"])
    evaluation = record.get("qa_evaluation")
    evaluation = {} if evaluation in (None, "not_run") else mapping(evaluation)
    return {
        "schema_version": SCHEMA_VERSION,
        **observed(record, ("run_id", "test_id", "execution_status", "exit_code", "launch_attempted",
                            "token_usage", "plan_ref", "plan_check", "started_at", "finished_at")),
        "axes": axes(mapping(evaluation.get("checks", {})), mapping(record.get("integrity", {}))),
    }


def read_batch_record(record):
    """Read batch.json, retaining historical absence at batch and attempt scope."""
    record = mapping(record)
    if "schema_version" in record:
        version(record["schema_version"])
    identifier(record.get("batch_id"))
    cases = record.get("cases")
    if not isinstance(cases, list):
        raise ContractError("INVALID_RECORD", "Expected batch cases")
    tests, runs, projected = set(), set(), []
    for case in cases:
        case = mapping(case)
        test_id = identifier(case.get("test_id"))
        if test_id in tests:
            raise ContractError("DUPLICATE_ID", test_id)
        tests.add(test_id)
        attempts = case.get("attempts")
        if not isinstance(attempts, list) or not attempts:
            raise ContractError("INVALID_RECORD", "Expected case attempts")
        for attempt in attempts:
            run_id = identifier(mapping(attempt).get("run_id"))
            if run_id in runs:
                raise ContractError("DUPLICATE_ID", run_id)
            runs.add(run_id)
        projected.append({
            "test_id": test_id, "verdict": case.get("verdict", UNKNOWN),
            "attempts": [{**observed(attempt, ("run_id", "execution_status", "verdict", "launch_attempted")),
                          "axes": axes(mapping(attempt.get("checks", {})), attempt)} for attempt in attempts],
        })
    return {
        "schema_version": SCHEMA_VERSION,
        **observed(record, ("batch_id", "target_id", "exit_code", "plan_ref", "token_usage", "cost")),
        "cases": projected,
    }


def replay_run(root: Path, run_id: str, skill_name: str, *, ab_variant=None, required_tools=()):
    from .codex_runner import parse_events

    """Re-evaluate STEP 4's two preserved layouts using only their local bytes."""
    identifier(run_id)
    if ab_variant is None:
        metadata = f"metadata/{run_id}/run_metadata.json"
        evidence_dir = f"traces/{run_id}"
        response_path = f"responses/{run_id}/response.md"
    else:
        if ab_variant not in ("A", "B"):
            raise ContractError("INVALID_ID", "Expected A or B")
        evidence_dir = f"metadata/step4-skill-ab/{run_id}/{ab_variant}"
        metadata = f"{evidence_dir}/execution.json"
        response_path = f"{evidence_dir}/response.md"
    refs = {}

    def read(kind, path, **options):
        ref, data = EvidenceRef.capture(root, UNKNOWN if ab_variant else run_id, kind, path, **options)
        refs[kind] = asdict(ref)
        return data

    recorded = mapping(strict_json(read("execution", metadata)))
    if "run_id" in recorded and recorded["run_id"] != run_id:
        raise ContractError("BROKEN_REFERENCE", "Run ID differs from its execution record")
    status = recorded.get("execution_status", UNKNOWN)
    trace = read("trace", f"{evidence_dir}/trace.jsonl", partial=status == "timeout", optional=True)
    telemetry = read("telemetry", f"{evidence_dir}/telemetry.json", optional=True)
    response = read("response", response_path, optional=True)
    read("stderr", f"{evidence_dir}/stderr.log", optional=True)
    projected = read_run_record(recorded)
    parsed, errors = parse_events(trace or b"")
    rows = strict_json(telemetry) if telemetry else []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ContractError("INVALID_RECORD", "Expected telemetry rows")
    loading, _ = qa_evidence.skill_injection(rows, skill_name)
    assessment = qa_evidence.evaluate(
        [event for _, event in parsed], status, loading, response.decode("utf-8") if response else None,
        required_tools, recorded.get("platform") == "win32" or ab_variant is not None,
        trace_errors=errors, cli_exit_code=recorded.get("exit_code"),
    )
    checks = assessment["checks"]
    verdict = assessment["verdict"]
    if trace is None:
        checks.update({Axis.CLI: UNKNOWN, Axis.RESPONSE: UNKNOWN, Axis.OPTIONAL_TOOLS: UNKNOWN})
        if status == "exited_zero" and verdict == "ERROR":
            verdict = "INCONCLUSIVE"
    elif not response:
        checks[Axis.RESPONSE] = UNKNOWN
        if verdict == "FAIL" and "FAIL" not in (checks[Axis.CLI], checks[Axis.INJECTION],
                                               *checks[Axis.REQUIRED_TOOLS].values()):
            verdict = "INCONCLUSIVE"
    if ab_variant:
        projected.update(experiment_id=run_id, variant=ab_variant)
        discovery = read("discovery", f"{evidence_dir}/skills-list.json", optional=True)
        if discovery:
            entries = strict_json(discovery)
            if isinstance(entries, list) and entries and all(
                isinstance(entry, dict) and not entry.get("errors") and isinstance(entry.get("skills"), list)
                and all(isinstance(skill, dict) for skill in entry["skills"]) for entry in entries
            ):
                checks[Axis.DISCOVERY] = "PASS" if any(
                    skill.get("name") == skill_name and skill.get("enabled") is True
                    for entry in entries for skill in entry["skills"]
                ) else "FAIL"
        invocation = read("invocation", f"{evidence_dir}/invocation.json", optional=True)
        argv = mapping(strict_json(invocation)).get("argv", []) if invocation else []
        projected["apps_disabled"] = (True if isinstance(argv, list) and any(
            argv[index:index + 2] == ["--disable", "apps"] for index in range(len(argv))
        ) else UNKNOWN)
    projected["axes"].update(axes(checks, recorded.get("integrity", {})))
    projected.update(
        evidence=refs, replay_verdict=verdict,
        command_executions=[{key: command[key] for key in ("tool", "status", "exit_code", "trace_line", "host_error")}
                            for command in assessment["command_executions"]],
    )
    return projected
