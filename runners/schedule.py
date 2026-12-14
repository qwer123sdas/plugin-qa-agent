"""Register an approved schedule and execute each UTC occurrence once."""

from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
import uuid

from . import batch, semantic
from .codex_runner import WindowsProcessJob, save_artifact
from .budget import Exhausted, SpendingLimits, remaining
from .contracts import identifier, verify_request
from .integrity import checked_path, json_sha256, regular
from .journal import Journal, binding, read, write
from .judge_adapter import JudgeError, JudgeOutput, OPENAI_SETTINGS
from .recovery import LaunchBlocked, execution_lock, launch_gate


MAX_JUDGE_ATTEMPTS = 10


def judge_attempt_ids(slot):
    yield slot
    for number in range(2, MAX_JUDGE_ATTEMPTS + 1):
        yield json_sha256([slot, number])


def location(root, target, name):
    identifier(target)
    identifier(name)
    directory = checked_path(root, "artifacts", stat.S_ISDIR)
    for part in ("schedules", target, name):
        directory /= part
        directory.mkdir(exist_ok=True)
        regular(directory, stat.S_ISDIR)
    return directory


def judge_binding():
    return json_sha256([OPENAI_SETTINGS, semantic.INSTRUCTIONS, semantic.JUDGMENT_SCHEMA,
                        semantic.QUALITY_RUBRIC, semantic.unified.POLICY_VERSION])


def register(directory, target, plan, plan_id, requests, starts_at, every, judge, spending):
    start = datetime.fromisoformat(starts_at)
    if start.utcoffset() is None or start.microsecond or every <= 0:
        raise ValueError("Use a timezone-qualified whole-second start and a positive interval")
    if judge and not semantic.valid_model(judge):
        raise ValueError("Invalid requested Judge model")
    with execution_lock(directory / "schedule.lock"):
        path = directory / "schedule.json"
        if path.exists():
            raise ValueError("Schedule already registered")
        write(path, {"version": 1, "target": target, "name": directory.name, "plan": str(plan.resolve()),
                     "plan_id": plan_id, "binding": binding(requests), "first_epoch": int(start.timestamp()),
                     "every_seconds": every, "judge_model": judge, "judge_binding": judge_binding(),
                     "spending": asdict(spending)})
    return path


def stop(directory):
    read(directory / "schedule.json")
    path = directory / "stopped.json"
    write(path, {"stopped_at": datetime.now(timezone.utc).isoformat()})
    return path


def due(schedule):
    return (int(time.time()) - schedule["first_epoch"]) // schedule["every_seconds"]


def occurrence_id(schedule, slot):
    epoch = schedule["first_epoch"] + slot * schedule["every_seconds"]
    return "batch-" + json_sha256([schedule["target"], schedule["name"], epoch])[:32]


def judge_child(model, instructions, data, timeout):
    env = {name: os.environ[name] for name in (
        "CODEX_API_KEY", "SYSTEMROOT", "WINDIR", "SSL_CERT_FILE", "SSL_CERT_DIR",
        "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
    ) if name in os.environ}
    command = [sys.executable, "-I", "-c",
               "import sys; sys.path.insert(0, sys.argv[1]); from runners.judge_worker import main; main()",
               str(Path(__file__).resolve().parent.parent)]
    payload = json.dumps([model, instructions, data]).encode()
    deadline = time.monotonic() + timeout
    try:
        child = subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL)
    except OSError:
        raise JudgeError("JUDGE_WORKER_START_FAILED", request_state="not_started") from None
    job = None
    try:
        if os.name == "nt":
            try:
                job = WindowsProcessJob(child)
            except OSError:
                pass
        output, _ = child.communicate(payload, timeout=max(0, deadline - time.monotonic()))
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        try:
            child.kill()
            child.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            raise JudgeError("JUDGE_WORKER_TERMINATION_UNCONFIRMED") from None
        if isinstance(error, KeyboardInterrupt):
            raise
        raise JudgeError("JUDGE_TIMEOUT") from None
    finally:
        if job is not None:
            job.close()
        child.stdin.close()
        child.stdout.close()
    if child.returncode:
        raise JudgeError("JUDGE_WORKER_FAILED")
    return json.loads(output)


def judge_attempt(journal, slot, input_hash, retry_limit, retry_rejected, *, isolate_requests=False):
    replacement = isolate_requests and journal.judge_replacement_approved(slot, input_hash)
    if replacement:
        retry_limit = 2
    previous = None
    for number, attempt in enumerate(judge_attempt_ids(slot), 1):
        if number == 1 and replacement:
            continue
        receipt = journal.receipt("judge", attempt)
        if receipt is None:
            if (journal.directory / f"judge-{attempt}-start.json").is_file():
                raise Exhausted("request_outcome_unconfirmed")
            if number == 1 or (number == 2 and replacement) or (retry_rejected and number <= retry_limit):
                return attempt, None
            return previous
        if receipt["input_sha256"] != input_hash:
            raise JudgeError("JUDGE_INPUT_CHANGED")
        if receipt["request_state"] != "rejected" or receipt["value"].get("http_status") != 429:
            return attempt, receipt
        previous = attempt, receipt
    return previous


def scheduled_judge(journal, model, run_id, instructions, data, *,
                    retry_limit=1, retry_rejected=False, isolate_requests=False):
    input_hash = json_sha256([model, instructions, data])
    if type(retry_limit) is not int or not 1 <= retry_limit <= MAX_JUDGE_ATTEMPTS:
        raise ValueError("Invalid approved Judge attempt limit")
    attempt_id, receipt = judge_attempt(journal, run_id, input_hash, retry_limit, retry_rejected,
                                        isolate_requests=isolate_requests)
    if receipt is None:
        receipt = launch_judge(journal, model, run_id, input_hash, instructions, data,
                               retry_limit, retry_rejected, isolate_requests)
    if receipt["request_state"] == "unknown":
        raise Exhausted("request_outcome_unconfirmed")
    value = dict(receipt["value"])
    if "error" in value:
        code = value.pop("error")
        raise JudgeError(code, **value)
    return JudgeOutput(**value["output"])


def launch_judge(journal, model, run_id, input_hash, instructions, data,
                 retry_limit, retry_rejected, isolate_requests):
    try:
        with launch_gate(journal.metadata):
            return record_judge(journal, model, run_id, input_hash, instructions, data,
                                retry_limit, retry_rejected, isolate_requests)
    except LaunchBlocked as error:
        raise Exhausted("launch_gate_unavailable") from error


def record_judge(journal, model, run_id, input_hash, instructions, data,
                 retry_limit, retry_rejected, isolate_requests):
    attempt_id, receipt = judge_attempt(journal, run_id, input_hash, retry_limit, retry_rejected,
                                        isolate_requests=isolate_requests)
    if receipt is None:
        try:
            journal.verify_recovery(isolate_requests=isolate_requests)
        except LaunchBlocked as error:
            raise Exhausted("request_outcome_unconfirmed") from error
        journal.budget.admit("judge")
        timeout = remaining(journal.deadline, OPENAI_SETTINGS["timeout_seconds"], "judge_time")
        journal.start_call("judge", attempt_id, input_sha256=input_hash, slot_id=run_id)
        try:
            value = judge_child(model, instructions, data, timeout)
            worker_terminated = True
        except JudgeError as error:
            value = {"error": str(error), **vars(error)}
            worker_terminated = str(error) != "JUDGE_WORKER_TERMINATION_UNCONFIRMED"
        output = value.get("output")
        state = "processed" if output else value["request_state"]
        usage = output["usage"] if output else value["usage"]
        if output and semantic.secret_present(output):
            value = {"error": "JUDGE_OUTPUT_REDACTION_REQUIRED", "usage": usage, "request_state": state}
        journal.finish_call("judge", attempt_id, input_sha256=input_hash, request_state=state,
                            usage=usage, value=value, slot_id=run_id, worker_terminated=worker_terminated)
        receipt = journal.receipt("judge", attempt_id)
    return receipt


def finish(journal, result):
    path = journal.revision / "job-result.json"
    result.update(batch_id=journal.batch_id, budget=journal.budget.summary())
    if any(result["budget"][name]["exceeded"] for name in ("tokens", "cost_microusd")):
        result["exit_code"] = result["exit_code"] or 1
        result["verdict"] = "BLOCKED"
    elif result["status"] == "BLOCKED" or result["exit_code"] == 1:
        result["verdict"] = "BLOCKED" if result["status"] == "BLOCKED" else result.get("verdict", "INCONCLUSIVE")
    write(path, result)
    report = [f"# Scheduled QA {journal.batch_id}", "",
              f"Outcome **{result.get('verdict') or result['status']}** · Exit {result['exit_code']}", ""]
    if result.get("reason"):
        report.extend([result["reason"], ""])
    for name in ("runtime_report", "evaluation_report", "previous_revision"):
        if result.get(name):
            evidence = Path(result[name])
            report.append(f"- [{name.replace('_', ' ')}](../{evidence.parent.name}/{evidence.name})")
    report.extend(["", "## Shared budget", "", "```json", json.dumps(result["budget"], indent=2), "```", ""])
    save_artifact(path.with_name("job-report.md"), "\n".join(report).encode(), os.environ.get("CODEX_API_KEY"))
    write(journal.directory / "latest.json", {"result": str(path), **result})
    journal.checkpoint_clock()
    return path, result["exit_code"]


def execute(root, directory, schedule, slot, prepare_plan, *, resume=False):
    if slot < 0 or slot > due(schedule):
        raise ValueError("The requested occurrence is outside the due slots")
    batch_id = occurrence_id(schedule, slot)
    job = directory / batch_id
    job.mkdir(exist_ok=True)
    regular(job, stat.S_ISDIR)
    print(batch_id, flush=True)
    try:
        with execution_lock(job / "job.lock"):
            latest_path = job / "latest.json"
            latest = read(latest_path) if latest_path.exists() else None
            if latest and (latest["status"] == "COMPLETED" or not resume):
                return Path(latest["result"]), latest["exit_code"]
            if not resume and (directory / "stopped.json").exists():
                raise ValueError("Schedule is stopped")
            if resume and not (job / "job-start.json").is_file():
                raise ValueError("Occurrence has no started job to resume")
            try:
                plan = Path(schedule["plan"])
                requests = prepare_plan(schedule["target"], plan, schedule["plan_id"], root)
                if binding(requests) != schedule["binding"] or judge_binding() != schedule["judge_binding"]:
                    raise ValueError("Approved plan, case, Runtime or evaluation configuration changed")
            except (OSError, ValueError, KeyError, TypeError) as error:
                path = job / f"blocked-{uuid.uuid4().hex}.json"
                write(path, {"batch_id": batch_id, "status": "BLOCKED", "exit_code": 1, "reason": str(error)})
                return path, 1
            journal = Journal(job, batch_id, requests, SpendingLimits.load(schedule["spending"]))
            result = {"slot": slot, "scheduled_epoch": schedule["first_epoch"] + slot * schedule["every_seconds"],
                      "previous_revision": latest["result"] if latest else None}
            try:
                journal.verify_recovery()
                canonical = journal.metadata / batch_id / "batch.json"
                if not canonical.is_file():
                    runtime, path = batch.run_batch(requests, journal=journal)
                    result["runtime_report"] = str(path)
                    journal.verify_recovery()
                    if any(journal.load_case(request.test_id) is None for request in requests):
                        return finish(journal, {**result, "status": "INTERRUPTED" if runtime["exit_code"] == 130
                                                else "BLOCKED", "exit_code": runtime["exit_code"]})
                    write(canonical, runtime)
                else:
                    runtime = read(canonical)
                    result["runtime_report"] = str(canonical)
                code = runtime["exit_code"]
                if schedule["judge_model"]:
                    for request in requests:
                        verify_request(request)
                    model = schedule["judge_model"]
                    evaluation = journal.metadata / f"evaluation-{uuid.uuid4().hex}"
                    evaluation.mkdir()
                    path, code = semantic.run_evaluation(
                        root, evaluation, schedule["target"], plan, schedule["plan_id"], batch_id,
                        model, "openai", lambda run_id, instructions, data: scheduled_judge(
                            journal, model, run_id, instructions, data
                        ), combine=True, journal=journal,
                    )
                    result["evaluation_report"] = str(path)
                    journal.verify_recovery()
                    if code == 130:
                        return finish(journal, {**result, "status": "INTERRUPTED", "exit_code": code})
                verdict = (read(path).get("batch_verdict") if schedule["judge_model"] else
                           next((status for status in ("ERROR", "FAIL", "BLOCKED", "INCONCLUSIVE", "PASS")
                                 if runtime["counts"][status]), "SKIPPED"))
                return finish(journal, {**result, "status": "COMPLETED", "exit_code": code, "verdict": verdict})
            except (LaunchBlocked, OSError, ValueError, KeyError, TypeError) as error:
                return finish(journal, {**result, "status": "BLOCKED", "exit_code": 1, "reason": str(error)})
            except KeyboardInterrupt:
                return finish(journal, {**result, "status": "INTERRUPTED", "exit_code": 130})
    except LaunchBlocked:
        print(f"{batch_id} is already running")
        return job, 1


def serve(root, directory, schedule, prepare_plan):
    with execution_lock(directory / "scheduler.lock"):
        last = -1
        while not (directory / "stopped.json").exists():
            slot = due(schedule)
            if slot > last:
                try:
                    path, code = execute(root, directory, schedule, slot, prepare_plan)
                except ValueError:
                    if (directory / "stopped.json").exists():
                        return 0
                    raise
                print(path, flush=True)
                if code == 130:
                    return code
                last = slot
            time.sleep(min(1, schedule["every_seconds"]))
    return 0
