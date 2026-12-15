"""Trusted broker for a reserved Codex Judge execution."""

from pathlib import Path

from runners.codex_runner import (
    LaunchNotStarted, build_command, isolated_environment, launch, resolve_executable, temporary_runtime,
)
from runners.contracts import ContractError, strict_json
from runners.telemetry import collect

from v2.contracts import require
from v2.state import encoded


def dispatch_judge(controller, workflow_id, revision, adapter, attempt_id, slot, project_root,
                   *, timeout=100, windows_profile="mxc"):
    """Reserve, launch once, preserve evidence, and settle before submitting a proposal."""
    handoff = adapter.prepare()
    require(handoff.command_id == "qa.judge.evaluate" and handoff.output_schema is not None, "ROLE_MISMATCH")
    artifacts = controller.artifacts

    def capture(kind, record):
        return artifacts.capture(kind, encoded(record).encode())

    with temporary_runtime(Path(project_root)) as temp:
        workspace, home = temp / "empty-workspace", temp / "empty-home"
        workspace.mkdir()
        for name in ("codex", "tmp", "appdata", "localappdata"):
            (home / name).mkdir(parents=True)
        schema = temp / "output-schema.json"
        schema.write_bytes(encoded(handoff.output_schema).encode())
        answer, stdout, stderr = (temp / name for name in ("answer", "stdout", "stderr"))
        argv = build_command(resolve_executable("codex"), workspace, answer, "read-only", windows_profile)
        argv[-1:-1] = ["--disable", "shell_tool", "--disable", "unified_exec", "--disable", "multi_agent",
                       "--disable", "multi_agent_v2", "--output-schema", str(schema)]
        prompt_ref = artifacts.capture("judge_prompt", handoff.stdin)
        schema_ref = artifacts.capture("judge_schema", schema.read_bytes())
        with collect() as (flags, telemetry):
            argv[-1:-1] = flags
            start_ref = capture("judge_dispatch", {"argv": argv, "task_id": handoff.task_id, "attempt_id": attempt_id,
                                                 "prompt_ref": prompt_ref, "schema_ref": schema_ref,
                                                 "workspace_entries": sorted(p.name for p in workspace.iterdir())})
            reservation = controller.reserve_attempt(workflow_id, revision, handoff.task_id, attempt_id, slot,
                                                     prompt_sha256=handoff.prompt_sha256)
            if not reservation["created"]:
                return {"state": "DUPLICATE_DISPATCH", "attempt": reservation["attempt"]}
            try:
                exit_code, termination = launch(argv, workspace, isolated_environment(home), handoff.stdin.decode(),
                                                stdout, stderr, timeout)
            except LaunchNotStarted:
                exit_code, termination = None, "launch_not_started"
            except OSError as error:
                exit_code, termination = None, type(error).__name__
        log, err, last = (path.read_bytes() if path.is_file() else b"" for path in (stdout, stderr, answer))
    stdout_ref = artifacts.capture("judge_trace", log)
    stderr_ref = artifacts.capture("judge_stderr", err)
    answer_ref = artifacts.capture("judge_answer", last)
    telemetry_ref = capture("judge_telemetry", telemetry)
    obs_ref = capture("judge_observation", {"stdout_ref": stdout_ref, "telemetry_ref": telemetry_ref,
                                          "exit_code": exit_code, "termination_confirmed": termination is None})
    refs = [prompt_ref, schema_ref, start_ref, stdout_ref, stderr_ref, answer_ref, telemetry_ref, obs_ref]
    details = {"evidence_refs": refs, "exit_code": exit_code, "termination": termination, "answer_ref": answer_ref,
               "telemetry_ref": telemetry_ref, "trace_ref": stdout_ref, "observation_ref": obs_ref,
               "models": sorted({e["model"] for e in telemetry if isinstance(e.get("model"), str)})}
    if termination == "launch_not_started":
        controller.settle_attempt(attempt_id, {"request_state": "not_started", "termination": "not_applicable",
                                  "code": "CODEX_HOST_NOT_STARTED", "evidence_refs": refs,
                                  "usage": {"tokens": 0, "cost_microusd": 0}})
        return details | {"state": "CODEX_HOST_NOT_STARTED", "tokens": 0}
    tokens = "NOT_OBSERVABLE"
    reason = "REQUEST_OUTCOME_UNCONFIRMED"
    try:
        events = [strict_json(line) for line in log.splitlines() if line.strip()]
        require(all(isinstance(e, dict) for e in events), "CODEX_HOST_OUTPUT_INVALID")
        sessions = [e["thread_id"] for e in events if e.get("type") == "thread.started"]
        completed = [e.get("usage", {}) for e in events if e.get("type") == "turn.completed"]
        details.update(sessions=sessions, usage=completed)
        if len(completed) == 1 and all(type(completed[0].get(k)) is int for k in ("input_tokens", "output_tokens")):
            tokens = completed[0]["input_tokens"] + completed[0]["output_tokens"]
        require(exit_code == 0 and termination is None and len(sessions) == len(completed) == 1,
                "REQUEST_OUTCOME_UNCONFIRMED")
        attempt = reservation["attempt"]
        proof = capture("judge_prompt_observation", {"attempt_id": attempt_id, "task_id": handoff.task_id,
                        "slot": attempt["slot"], "input_sha256": attempt["input_sha256"], "session_id": sessions[0],
                        "stdout_ref": stdout_ref, "telemetry_ref": telemetry_ref})
        refs.append(proof)
        usage = {"tokens": tokens, "cost_microusd": "NOT_OBSERVABLE"}
        controller.settle_attempt(attempt_id, {"request_state": "processed", "termination": "confirmed",
                                  "code": "JUDGE_COMPLETED", "usage": usage, "evidence_refs": refs,
                                  "prompt_observation_ref": proof})
    except (ValueError, TypeError, KeyError) as error:
        if isinstance(error, ContractError):
            reason = error.code
        controller.settle_attempt(attempt_id, {"request_state": "unknown", "termination": "unconfirmed",
                                  "code": reason, "evidence_refs": refs,
                                  "usage": {"tokens": tokens, "cost_microusd": "NOT_OBSERVABLE"}})
        return details | {"state": "REQUEST_OUTCOME_UNCONFIRMED", "reason": reason, "tokens": tokens}
    try:
        messages = [e["item"]["text"] for e in events if e.get("type") == "item.completed"
                    and e.get("item", {}).get("type") == "agent_message"]
        require(messages and strict_json(messages[-1]) == strict_json(last), "EVIDENCE_CHANGED")
    except (ValueError, TypeError, KeyError) as error:
        return details | {"state": "JUDGE_OUTPUT_INVALID", "reason": getattr(error, "code", "INVALID_JSON"),
                          "tokens": tokens}
    collected = adapter.collect(handoff, stdout=log, stderr=err, exit_code=exit_code)
    state = "SUBMITTED" if collected["status"] == "SUBMITTED" else "JUDGE_OUTPUT_INVALID"
    return details | {"state": state, "tokens": tokens, "collection": collected,
                      "submission_id": "codex-" + handoff.prompt_sha256 if state == "SUBMITTED" else None}
