"""Connect the approved Codex Runtime QA stages with durable evidence handoffs."""

from dataclasses import asdict
from datetime import datetime, timezone
import os
from pathlib import Path
import stat
import uuid

from . import batch, regression, semantic, slot_import
from .budget import Exhausted, SpendingLimits
from .candidate_repair import repair_candidate
from .codex_runner import save_artifact
from .contracts import ContractError, strict_json
from .failure_analysis import analyze_evaluation
from .historical import EvidenceRef
from .integrity import checked_path, file_manifest, json_sha256, read_regular, regular, sha256
from .judge_adapter import JudgeError
from .journal import Journal, binding, read, write
from .recovery import LaunchBlocked
from .schedule import judge_attempt, judge_attempt_ids, judge_binding, scheduled_judge


def identity(prefix):
    return f"{prefix}-{uuid.uuid4().hex}"


class PendingApproval(ValueError):
    pass


def priority_outcome(sessions, priority):
    by_vote = [{row["test_id"]: row["attempts"][-1] for row in session["cases"] if row["attempts"]}
               for session in sessions]
    verdicts = {test_id: [vote.get(test_id, {}).get("verdict", "PENDING") for vote in by_vote]
                for test_id in priority}
    disagreements = []
    if len(by_vote) != regression.JUDGMENTS_PER_RESPONSE:
        return {"state": "HELD", "verdicts": verdicts, "disagreements": disagreements}
    vectors = [{test_id: {(row["engine"], row["check_id"]): row["status"] for row in vote[test_id]["checks"]}
                for test_id in priority if test_id in vote
                and (vote[test_id].get("semantic") or {}).get("judge_status") == "COMPLETED"} for vote in by_vote]
    for test_id in sorted(vectors[0].keys() & vectors[1].keys()):
        first, second = (vector[test_id] for vector in vectors)
        for engine, check_id in sorted(first.keys() | second.keys()):
            states = [vector.get((engine, check_id), "UNOBSERVED") for vector in (first, second)]
            if states[0] != states[1]:
                disagreements.append({"test_id": test_id, "engine": engine, "check_id": check_id, "votes": states})
    passed = (not disagreements and all(set(votes) == {"PASS"} for votes in verdicts.values())
              and all(vector.keys() == set(priority) for vector in vectors))
    return {"state": "PASS" if passed else "HELD", "verdicts": verdicts, "disagreements": disagreements}


class Pipeline:
    def __init__(self, root, directory, options, *, regression_stage=None, judge_attempt_limit=1):
        self.root = root
        self.directory = directory
        self.artifacts = directory.parent.parent
        self.options = options
        self.target = options["target"]
        self.stages = {}
        self.journals = {}
        self.regression_stage = regression_stage or ("plan" if "local_candidate" in options else "full")
        self.judge_attempt_limit = judge_attempt_limit
        self.execution_contract = None
        self.baseline_judge_archive = None

    def reserve(self, stage, prefix, *, fresh=False):
        marker = self.directory / f"{stage}-id.json"
        if fresh or not marker.exists():
            write(marker, {"id": identity(prefix)})
        location = self.directory.parent / semantic.artifact_id(read(marker)["id"], prefix + "-")
        location.mkdir(exist_ok=True)
        regular(location, stat.S_ISDIR)
        return location

    def stage(self, name, location, filename, operation, *, replace_interrupted=False):
        path = location / filename
        marker = self.directory / f"{name}-done.json"
        self.stages[name] = {"state": "RUNNING", "location": location.name}
        if marker.exists():
            ref = read(marker)
            if ref["path"] != path.relative_to(self.artifacts).as_posix():
                raise ContractError("EVIDENCE_CHANGED", "Stage receipt location changed")
            result = strict_json(EvidenceRef(**ref).resolve(self.artifacts))
        else:
            if path.exists() and replace_interrupted and read(path)["status"] in {"INTERRUPTED", "BLOCKED_RETRY"}:
                location = self.reserve(name, location.name.rsplit("-", 1)[0], fresh=True)
                path = location / filename
                self.stages[name]["location"] = location.name
            if not path.exists() or read(path).get("status") in {"INTERRUPTED", "BLOCKED_RETRY"}:
                try:
                    operation(location)
                except (OSError, ValueError, KeyError, TypeError, KeyboardInterrupt):
                    if path.is_file():
                        self.stages[name]["partial_report"] = path.relative_to(self.artifacts).as_posix()
                    raise
            kind = location.name.rsplit("-", 1)[0] if location != self.directory else name
            ref, result = regression.capture(self.artifacts, location.name, kind, filename)
            if result.get("status") not in {"INTERRUPTED", "BLOCKED_RETRY"}:
                write(marker, ref)
        self.stages[name] = {"state": result.get("status", "COMPLETED"), "evidence": ref}
        if result.get("status") == "INTERRUPTED":
            raise KeyboardInterrupt
        if result.get("status") == "BLOCKED_RETRY":
            raise LaunchBlocked(result["error"])
        return result

    def journal(self, name, requests, batch_id):
        if name not in self.journals:
            location = self.directory / name
            location.mkdir(exist_ok=True)
            regular(location, stat.S_ISDIR)
            marker = location / "binding.json"
            expected = {"binding": binding(requests), "batch_id": batch_id}
            if marker.exists():
                if read(marker) != expected:
                    raise ContractError("PLAN_CHANGED", "Checkpoint inputs changed")
            else:
                write(marker, expected)
            self.journals[name] = Journal(location, batch_id, requests, SpendingLimits.load({}),
                                          session_window=self.options.get("mode") == "regression")
        return self.journals[name]

    def runtime(self, name, requests, *, imports=None, quarantine=None, isolate=False, allow_partial=False,
                allowed_cases=None):
        location = self.reserve(name, "batch")
        journal = self.journal(name, requests, location.name)
        partial = None

        def execute(directory):
            nonlocal partial
            journal.verify_recovery(isolate_requests=isolate)
            complete = all(journal.load_case(request.test_id) is not None for request in requests)
            recovered_preflight = None
            if complete:
                for clock in sorted(journal.directory.glob("*-clock.json"), key=lambda path: path.stat().st_mtime_ns,
                                    reverse=True):
                    revision = journal.metadata / clock.name.removesuffix("-clock.json")
                    previous = revision / "batch.json"
                    if previous.is_file():
                        report = read(previous)
                        if (report["batch_id"] == location.name and report["exit_code"] != 130
                                and report["cases"] == [journal.load_case(request.test_id) for request in requests]):
                            write(directory / "batch.json", report)
                            return
                    if (revision / "preflight.json").is_file() and recovered_preflight is None:
                        recovered_preflight = read(revision / "preflight.json")
            report, path = batch.run_batch(requests, journal=journal, recovered_preflight=recovered_preflight,
                                           isolate_requests=isolate, external_quarantine=quarantine,
                                           allowed_cases=allowed_cases)
            self.stages[name]["partial_report"] = path.relative_to(self.artifacts).as_posix()
            if report["exit_code"] == 130:
                raise KeyboardInterrupt
            journal.verify_recovery(isolate_requests=isolate)
            if any(journal.load_case(request.test_id) is None for request in requests):
                partial = report
                reason = "runtime_service_rate_limit" if any(
                    attempt["execution_status"] in {"usage_limited", "rate_limited"}
                    for case in report["cases"] for attempt in case["attempts"]
                ) else "Runtime has unfinished cases"
                raise LaunchBlocked(reason)
            write(directory / "batch.json", report)

        for test_id, (_, _, imported) in (imports or {}).items():
            started = any(entry["kind"] == "runtime" and entry["test_id"] == test_id for entry, _ in journal.calls())
            if journal.load_case(test_id) is None and not started:
                journal.save_case({**imported["case"], "runtime_import": {
                    key: imported[key] for key in ("archive", "batch", "round", "side")
                }})
        try:
            runtime = self.stage(name, location, "batch.json", execute)
        except LaunchBlocked as error:
            if not allow_partial or partial is None:
                raise
            path = self.stages[name]["partial_report"]
            ref, _ = EvidenceRef.capture(self.artifacts, location.name, "batch", path)
            self.stages[name].update(state="PARTIAL", evidence=asdict(ref), resume_required=str(error))
            runtime = partial
        self.stages[name]["counts"] = runtime["counts"]
        self.stages[name]["preflight"] = {check: observation["status"]
                                         for check, observation in runtime["preflight"].items()
                                         if "status" in observation}
        return runtime, journal

    def evaluation(self, name, requests, batch_id, journal, *, previous=None,
                   imports=None, vote=None, isolate=False, partial_batch=None, logical_name=None,
                   side=None, selected_cases=None, offline=False):
        first = requests[0]
        journal.verify_recovery(isolate_requests=isolate)

        def execute(directory):
            model = self.options["judge_model"]

            def adapter(run_id, instructions, data, test_id=None):
                logical = logical_name or name
                if self.execution_contract:
                    revised = self.execution_contract.logical_vote(logical, test_id)
                    if revised != logical:
                        legacy = json_sha256([logical, run_id])
                        for old_id in judge_attempt_ids(legacy):
                            if (journal.directory / f"judge-{old_id}-start.json").is_file():
                                old = journal.receipt("judge", old_id)
                                if old is None or old["request_state"] == "unknown":
                                    raise Exhausted("request_outcome_unconfirmed")
                    logical = revised
                receipt_id = json_sha256([logical, run_id])
                if offline:
                    _, receipt = judge_attempt(journal, receipt_id, json_sha256([model, instructions, data]), 1, False)
                    if receipt is None:
                        raise JudgeError("JUDGE_PLAN_NO_CALL")
                return scheduled_judge(journal, model, receipt_id, instructions, data,
                                       isolate_requests=isolate,
                                       retry_limit=self.judge_attempt_limit if not offline else 1,
                                       retry_rejected=self.judge_attempt_limit > 1 and not offline)

            baseline_judge = None
            if self.baseline_judge_archive and side in ("round-1-baseline", "round-2-baseline"):
                source, contract_sha256 = self.baseline_judge_archive

                def baseline_judge(run_id, instructions, data):
                    slot = json_sha256([f"{logical_name}-{contract_sha256}", run_id])
                    return slot_import.judge_receipt(
                        self.artifacts, source / side, slot, judge_attempt_ids(slot), model,
                        json_sha256([model, instructions, data]),
                    )

            _, code = semantic.run_evaluation(
                self.root, directory, self.target, first.plan_ref.path, first.plan_ref.plan_id, batch_id,
                model, "openai", adapter, previous, combine=True, journal=journal, imports=imports, vote=vote,
                stop_on_service_limit=True,
                partial_batch=partial_batch, isolate_requests=isolate, execution_contract=self.execution_contract,
                side=side, selected_cases=selected_cases,
                baseline_judge=baseline_judge,
                polarity_cases=self.execution_contract.polarity_cases if self.execution_contract else (),
            )
            self.stages[name]["partial_report"] = (directory / "evaluation.json").relative_to(self.artifacts).as_posix()
            if code != 130:
                journal.verify_recovery(isolate_requests=isolate)

        result = self.stage(name, self.reserve(name, "evaluation"), "evaluation.json", execute,
                            replace_interrupted=True)
        self.stages[name]["verdict"] = result["batch_verdict"]
        return result

    def verify_regression(self, repair_id, workspace, prepare_baseline):
        local = self.options.get("local_candidate")
        priority = self.options.get("priority_cases", [])
        phase = self.regression_stage
        contract = self.execution_contract
        slots = {}
        contract_tag = f"-v{contract.version}-{contract.sha256[:12]}" if contract else ""
        stage_name = f"regression{contract_tag}"
        recovery = contract.recovery_sha256 if contract else None
        evaluation_tag = contract_tag + (f"-judge-recovery-{recovery[:12]}" if recovery else "")
        location = self.reserve(stage_name, "regression")
        deltas = self.directory / f"{identity('slot-checkpoint')}.json"
        gate = self.directory / f"priority{evaluation_tag}-done.json"
        if contract:
            self.stages["execution_contract"] = {
                "state": "VERIFIED", "sha256": contract.sha256, "parent_plan": contract.parent,
                "windows": contract.windows, "windows_evidence": contract.windows_refs,
            }
            self.stages["priority"] = {"state": "HELD", "required_cases": priority}
            if recovery:
                self.stages["execution_contract"]["judge_recovery_sha256"] = recovery
        prior_judge_calls = (set(self.directory.glob("round-*/judge-*-start.json")) if contract else set())

        def record_slots(name, requests, imports, quarantine, journal=None, sessions=()):
            decisions = {}
            if self.options.get("preserved_regression"):
                decisions = read(self.directory / f"{name}-imports.json")["slots"]
            rows = {}
            for request in requests:
                test_id = request.test_id
                saved = journal.load_case(test_id) if journal else None
                run_id = saved["attempts"][-1]["run_id"] if saved else None
                votes, details = [], []
                for vote in range(1, regression.JUDGMENTS_PER_RESPONSE + 1):
                    state = "WAITING_RUNTIME" if not run_id else "PENDING"
                    detail = {"number": vote, "reason": "NO_VALID_RUNTIME" if not run_id else "NO_COMPATIBLE_RECEIPT"}
                    if journal and run_id:
                        logical = f"{name}-vote-{vote}"
                        legacy_id = json_sha256([logical, run_id])
                        if contract:
                            logical = contract.logical_vote(logical, test_id)
                        slot_id = json_sha256([logical, run_id])
                        if legacy_id != slot_id:
                            legacy_start = journal.directory / f"judge-{legacy_id}-start.json"
                            legacy_receipt = journal.receipt("judge", legacy_id)
                            if legacy_start.is_file() and (legacy_receipt is None
                                                          or legacy_receipt["request_state"] == "unknown"):
                                detail.update(reason="REQUEST_OUTCOME_UNCONFIRMED", legacy_receipt=legacy_id)
                                state = "UNKNOWN"
                            elif legacy_receipt:
                                detail.update(reason="EVALUATION_CONDITIONS_CHANGED", legacy_receipt=legacy_id)
                                state = "REEVALUATE"
                        for attempt_id in judge_attempt_ids(slot_id):
                            receipt = journal.receipt("judge", attempt_id)
                            if receipt:
                                state = receipt["request_state"].upper()
                                detail.update(reason="JOURNAL_RECEIPT", receipt=attempt_id)
                            elif (journal.directory / f"judge-{attempt_id}-start.json").is_file():
                                state = "UNKNOWN"
                                detail.update(reason="REQUEST_OUTCOME_UNCONFIRMED", receipt=attempt_id)
                    if vote <= len(sessions):
                        attempt = next((row["attempts"][-1] for row in sessions[vote - 1]["cases"]
                                        if row["test_id"] == test_id and row["attempts"]), {})
                        assessed = attempt.get("semantic") or {}
                        if assessed.get("judge_status") == "COMPLETED":
                            imported = assessed.get("judge_import")
                            start_path = journal.directory / f"judge-{detail.get('receipt')}-start.json"
                            state = "REUSED" if imported or start_path in prior_judge_calls else "PROCESSED"
                            detail.update(reason="COMPATIBLE_RECEIPT", verdict=attempt["verdict"],
                                          judge_import=imported, input_sha256=assessed["judge_input_sha256"])
                    votes.append(state)
                    details.append({**detail, "status": state})
                rows[test_id] = {"runtime": "CHECKPOINTED" if saved else "QUARANTINED" if test_id in quarantine
                                 else "IMPORTABLE" if test_id in imports else "PENDING",
                                 "run_id": run_id or quarantine.get(test_id),
                                 "import": decisions.get(test_id), "judge": votes}
                if contract:
                    rows[test_id]["votes"] = details
                    rows[test_id]["runtime_reason"] = ("COMPLETED_FROZEN_RUNTIME" if saved else
                                                       "REQUEST_OUTCOME_UNCONFIRMED" if test_id in quarantine else
                                                       "COMPATIBLE_ARCHIVE" if test_id in imports else "NOT_EXECUTED")
            slots[name] = {"plan_ref": requests[0].plan_ref.record(), "cases": rows}
            record = {"phase": phase, "slots": slots}
            if contract:
                record.update(execution_contract_sha256=contract.sha256, preserved_requests=contract.preserved,
                              priority=self.stages["priority"])
            write(deltas, record)

        def require_priority():
            if not gate.is_file():
                raise LaunchBlocked("PRIORITY_CASES_NOT_VERIFIED")
            bound = read(gate)
            if bound["candidate"] != local or bound["cases"] != priority:
                raise ContractError("PRIORITY_BINDING_CHANGED", "Priority evidence no longer matches the candidate")
            if contract and (bound["execution_contract_sha256"] != contract.sha256
                             or bound["windows"] != contract.windows
                             or bound.get("judge_recovery_sha256") != recovery):
                raise ContractError("PRIORITY_BINDING_CHANGED", "Priority execution contract changed")
            sessions = [strict_json(EvidenceRef(**ref).resolve(self.artifacts)) for ref in bound["evaluations"]]
            if contract:
                outcome = priority_outcome(sessions, priority)
                if (outcome["state"] != "PASS"
                        or len({session["evaluation_id"] for session in sessions}) != regression.JUDGMENTS_PER_RESPONSE
                        or len({session["batch_id"] for session in sessions}) != 1
                        or len({json_sha256(session["plan_ref"]) for session in sessions}) != 1
                        or any(session["execution_contract_sha256"] != contract.sha256
                               or session["target_id"] != self.target
                               or session["requested_model"] != self.options["judge_model"] for session in sessions)):
                    raise ContractError("PRIORITY_EVIDENCE_INVALID", "Priority gate has no independent passing evidence")
                self.stages["priority"].update(**outcome, gate=gate.name)

        def execute(directory):
            prior = directory / "regression.json"
            if prior.is_file():
                write(directory / f"{identity('regression-revision')}.json", read(prior))
            service_blocked = set()
            if local and phase == "priority" and not contract:
                probe = self.directory / "round-1-candidate" / f"case-{priority[0]}.json"
                if not probe.is_file() or read(probe)["attempts"][-1]["turn_completed"] is not True:
                    raise LaunchBlocked("RUNTIME_PROBE_NOT_COMPLETED")

            def execute_side(number, label, requests, side, checkpoint):
                name = f"round-{number}-{label}"
                imports, quarantine = self.import_side(name, number, label, requests)
                allowed = None
                if local:
                    test_ids = {request.test_id for request in requests}
                    regression.require(set(priority) <= test_ids, "PRIORITY_CASE_NOT_FROZEN")
                    allowed = set()
                    if phase == "full":
                        require_priority()
                        allowed = None
                    elif phase in ("runtime-probe", "priority") and (number, label) == (1, "candidate"):
                        allowed = {priority[0]} if phase == "runtime-probe" else set(priority)
                        if phase == "runtime-probe":
                            probe = next(request for request in requests if request.test_id == priority[0])
                            regression.require(probe.max_attempts == 1, "RUNTIME_PROBE_RETRY_NOT_ALLOWED")
                if "runtime" in service_blocked:
                    allowed = set()
                try:
                    runtime, journal = self.runtime(name, requests, imports=imports, quarantine=quarantine,
                                                    isolate=True, allow_partial=True, allowed_cases=allowed)
                except LaunchBlocked as error:
                    side.update(resume_required=str(error))
                    if str(error) == "runtime_service_rate_limit":
                        service_blocked.add("runtime")
                    record_slots(name, requests, imports, quarantine)
                    checkpoint()
                    return []
                side.update(batch_id=runtime["batch_id"], batch=self.stages[name]["evidence"],
                            runtime_exit_code=runtime["exit_code"], evaluations=[])
                partial = None
                if reason := self.stages[name].get("resume_required"):
                    side["resume_required"] = reason
                    partial = side["batch"]
                    if reason == "runtime_service_rate_limit":
                        service_blocked.add("runtime")
                    if allowed != set() and any(
                        runtime["preflight"].get(check, {}).get("status") == "BLOCKED"
                        for check in ("cli", "authentication", "sandbox_engine")
                    ):
                        service_blocked.add("runtime")
                checkpoint()
                quarantine = {**quarantine, **runtime.get("quarantined", {})}
                record_slots(name, requests, imports, quarantine, journal)
                offline_priority = contract and phase == "plan" and (number, label) == (1, "candidate")
                if local and not offline_priority and (phase in ("plan", "runtime-probe")
                                                       or (phase == "priority" and not allowed)):
                    side["resume_required"] = "STAGED_REGRESSION"
                    return []
                if not any(journal.load_case(request.test_id) for request in requests):
                    return []
                active_imports = {test_id: entry for test_id, entry in imports.items()
                                  if (journal.load_case(test_id) or {}).get("runtime_import")}
                sessions = []
                for vote in range(1, regression.JUDGMENTS_PER_RESPONSE + 1):
                    if "judge" in service_blocked:
                        side.update(resume_required="judge_service_rate_limit")
                        break
                    evaluation = f"{name}-vote-{vote}"
                    selection = "-offline" if offline_priority else "-priority" if contract and phase == "priority" else ""
                    if offline_priority:
                        receipts = sorted((path.name, sha256(read_regular(path)))
                                          for path in journal.directory.glob("judge-*-receipt.json"))
                        selection += f"-{json_sha256(receipts)[:12]}"
                    revised = f"{evaluation}{evaluation_tag}{selection}"
                    revision = f"{revised}-partial-{partial['sha256'][:12]}" if partial else revised
                    try:
                        session = self.evaluation(revision, requests, runtime["batch_id"], journal,
                                                  previous=sessions[-1]["evaluation_id"] if sessions else None,
                                                  imports=active_imports, vote=vote, isolate=True,
                                                  partial_batch=partial, logical_name=evaluation, side=name,
                                                  selected_cases=set(priority) if contract and phase in ("plan", "priority")
                                                  else None, offline=bool(offline_priority))
                    except LaunchBlocked as error:
                        side.update(resume_required=str(error))
                        if str(error) == "judge_service_rate_limit":
                            service_blocked.add("judge")
                        record_slots(name, requests, imports, quarantine, journal)
                        checkpoint()
                        break
                    regression.require(session.get("batch") == side["batch"], "BATCH_EVIDENCE_CHANGED")
                    sessions.append(session)
                    if session.get("quarantined"):
                        side["resume_required"] = "request_outcome_unconfirmed"
                    side["evaluations"].append({"evaluation_id": session["evaluation_id"],
                                                "report": self.stages[revision]["evidence"],
                                                "status": session["status"], "verdict": session["batch_verdict"]})
                    checkpoint()
                    record_slots(name, requests, imports, quarantine, journal, sessions)
                if local and (phase == "priority" or offline_priority) and len(sessions) == regression.JUDGMENTS_PER_RESPONSE:
                    if contract:
                        outcome = priority_outcome(sessions, priority)
                        passed = outcome["state"] == "PASS"
                        self.stages["priority"].update(outcome)
                    else:
                        by_vote = [{row["test_id"]: row["attempts"][-1] for row in session["cases"]}
                                   for session in sessions]
                        passed = all(test_id in vote and vote[test_id]["verdict"] == "PASS"
                                     and (vote[test_id].get("semantic") or {}).get("judge_status") == "COMPLETED"
                                     for test_id in priority for vote in by_vote)
                    if passed and not gate.exists():
                        proof = {"candidate": local, "cases": priority,
                                 "evaluations": [link["report"] for link in side["evaluations"]]}
                        if contract:
                            proof.update(execution_contract_sha256=contract.sha256, windows=contract.windows)
                        if recovery:
                            proof["judge_recovery_sha256"] = recovery
                        write(gate, proof)
                    if contract:
                        if passed:
                            self.stages["priority"]["gate"] = gate.name
                        record_slots(name, requests, imports, quarantine, journal, sessions)
                return sessions

            regression.verify_candidate(
                self.root, directory, workspace, self.target, repair_id, self.options["judge_model"], prepare_baseline,
                execute_side=execute_side, local=local, windows_profile=self.options.get("windows_profile"),
                execution_contract=contract,
            )
        if contract and (phase == "full" or gate.exists()):
            require_priority()
        reused = (location / "regression.json").is_file() and read(location / "regression.json")["status"] == "VERIFIED"
        result = self.stage(stage_name, location, "regression.json", execute)
        if reused:
            baseline, package = prepare_baseline()
            verified = {}
            if local:
                regression.prepare_local_candidate(self.root, location, workspace, package, baseline, local, verified)
            else:
                regression.prepare_candidate(self.root, location, workspace, repair_id, package, baseline, verified)
            regression.require(all(result["candidate"].get(key) == value
                                   for key, value in verified["candidate"].items()), "CANDIDATE_MANIFEST_MISMATCH")
            for pair in result["rounds"]:
                for side in regression.SIDES:
                    EvidenceRef(**pair[side]["batch"]).resolve(self.artifacts)
                    for evaluation in pair[side]["evaluations"]:
                        EvidenceRef(**evaluation["report"]).resolve(self.artifacts)
        return result

    def import_side(self, name, number, side, requests):
        bound = self.options.get("preserved_regression")
        if not bound:
            return {}, {}
        path = bound_file(bound)
        raw = read_regular(path)
        if sha256(raw) != bound["sha256"]:
            raise ContractError("INPUT_CHANGED", "The preserved regression report changed during import")
        archive = slot_import.load(path, raw, requests, self.options["judge_model"], number, side)
        imported, quarantine, decisions = {}, {}, {}
        for request in requests:
            test_id = request.test_id
            # A known unfinished call in a matching external slot must survive the import.
            if archive.batch.get("plan_ref") == request.plan_ref.record():
                matching = [item for item in archive.batch["cases"] if item["test_id"] == test_id]
                if len(matching) == 1:
                    attempt = matching[0]["attempts"][-1]
                    if attempt["launch_attempted"] is True and not attempt.get("turn_completed"):
                        quarantine[test_id] = attempt["run_id"]
                        decisions[test_id] = {"status": "QUARANTINED", "run_id": attempt["run_id"]}
                        continue
            try:
                entry = archive.runtime(request, telemetry=os.environ.get("PLUGIN_QA_CAPTURE_TELEMETRY") == "1")
            except (OSError, ValueError, TypeError, KeyError) as error:
                decisions[test_id] = {"status": "REJECTED", "reason": getattr(error, "code", str(error))}
            else:
                imported[test_id] = (archive, request, entry)
                decisions[test_id] = {"status": "IMPORTED", "run_id": entry["run_id"], "response": entry["response"]}
        marker = self.directory / f"{name}-imports.json"
        record = {"source": bound, "slots": decisions}
        if marker.exists() and read(marker) != record:
            raise ContractError("EVIDENCE_CHANGED", "Preserved slot evidence changed after import")
        if not marker.exists():
            write(marker, record)
        return imported, quarantine

    def finish(self, status, reason, code):
        path = self.directory / "pipeline.json"
        report = {"version": 1, "pipeline_id": self.directory.name, "target_id": self.target,
                  "scope": "codex-runtime", "mode": self.options["mode"], "status": status,
                  "reason": reason, "exit_code": code, "stages": self.stages,
                  "finished_at": datetime.now(timezone.utc).isoformat()}
        for name in ("draft", "requirements", "plan", "runtime", "evaluation", "analysis", "repair", "regression"):
            self.stages.setdefault(name, {"state": "NOT_RUN"})
        if path.exists():
            write(self.directory / f"{identity('pipeline-result')}.json", read(path))
        write(path, report)
        lines = [f"# Codex Runtime QA {self.directory.name}", "", f"**{status}** · {reason}", "",
                 "| Stage | Status | Evidence |", "| --- | --- | --- |"]
        for name, stage in self.stages.items():
            evidence = (stage.get("evidence") or {}).get("path") or stage.get("partial_report")
            link = f"[JSON](../../{evidence})" if evidence else ""
            lines.append(f"| {name} | {stage['state']} | {link} |")
        report_path = self.directory / "report.md"
        temporary = self.directory / f".{uuid.uuid4().hex}.pending"
        save_artifact(temporary, ("\n".join(lines) + "\n").encode(), os.environ.get("CODEX_API_KEY"))
        temporary.replace(report_path)
        return path, code

    def failed_stage(self, state):
        for stage in self.stages.values():
            if stage["state"] == "RUNNING":
                stage["state"] = state


def bind_file(path):
    return {"path": str(path.absolute()), "sha256": sha256(read_regular(path))}


def bound_file(record):
    path = Path(record["path"])
    if bind_file(path) != record:
        raise ContractError("INPUT_CHANGED", "A preserved pipeline input changed")
    return path


def run(pipeline, package, requests, workspace, *, batch_id=None, repair_id=None):
    """Execute the mode after its source, requirements and plan have been checked."""
    first = requests[0]
    ref = first.plan_ref
    root, target, options = pipeline.root, pipeline.target, pipeline.options

    def prepare_baseline():
        return requests, package

    if options["mode"] == "regression":
        result = pipeline.verify_regression(repair_id, workspace, prepare_baseline)
        return regression_result(result)

    if options["mode"] == "evaluate":
        semantic.artifact_id(batch_id, "batch-")
        existing = pipeline.artifacts / "metadata" / batch_id
        runtime = pipeline.stage("runtime", existing, "batch.json", lambda _: read(existing / "batch.json"))
        journal = pipeline.journal("evaluation-only", requests, batch_id)
    else:
        runtime, journal = pipeline.runtime("runtime", requests)
    evaluation = pipeline.evaluation("evaluation", requests, runtime["batch_id"], journal)
    if "batch" in evaluation and evaluation["batch"] != pipeline.stages["runtime"]["evidence"]:
        raise ContractError("BATCH_EVIDENCE_CHANGED", "Evaluation and Runtime checkpoint refer to different evidence")
    verdict = evaluation["batch_verdict"]
    if options["mode"] == "evaluate" or verdict in {"PASS", "SKIPPED"}:
        if evaluation["status"] != "COMPLETED":
            return "ERROR", evaluation.get("error", "EVALUATION_FAILED"), 2
        return evaluated(verdict)

    analysis = pipeline.stage(
        "analysis", pipeline.reserve("analysis", "analysis"), "failure-analysis.json",
        lambda directory: analyze_evaluation(root, directory, target, evaluation["evaluation_id"],
                                             ref.path, ref.plan_id),
        replace_interrupted=True,
    )
    if evaluation["status"] != "COMPLETED":
        return "ERROR", evaluation.get("error", "EVALUATION_FAILED"), 2
    if analysis["status"] != "COMPLETED":
        return "ERROR", analysis.get("error", "ANALYSIS_FAILED"), 2
    if options["no_repair"]:
        return evaluated(verdict, "REPAIR_DISABLED")
    if verdict != "FAIL" or not analysis["auto_repair_targets"]:
        return evaluated(verdict, "INSUFFICIENT_REPAIR_EVIDENCE")

    def repair(directory):
        journal.verify_recovery()
        model = options["repair_model"]
        prepared_path = directory / "repair-prepared.json"
        if prepared_path.exists():
            prepared = read(prepared_path)
            intended = f"{workspace}/candidates/{directory.name}"
            if prepared["planned_candidate_path"] != intended:
                raise ContractError("CANDIDATE_PATH_MISMATCH", "Prepared candidate location changed")
            if os.path.lexists(root / intended):
                candidate = checked_path(root, intended, stat.S_ISDIR)
                if json_sha256(file_manifest(candidate)) != prepared["after_sha256"]:
                    raise ContractError("CANDIDATE_MANIFEST_MISMATCH", "Prepared candidate bytes changed")
                write(directory / "repair.json", {**prepared, "status": "APPLIED", "qa_status": "NOT_RUN",
                                                  "candidate_path": intended})
                return

        def adapter(model, data):
            receipt_id = json_sha256(["repair", data])
            return scheduled_judge(journal, model, receipt_id, None, data)

        repair_candidate(root, directory, workspace, target, options["target_config"], analysis["analysis_id"],
                         ref.path, ref.plan_id, model, adapter=adapter)
        journal.verify_recovery()

    repair_location = pipeline.reserve("repair", "repair")
    if ((repair_location / "repair-start.json").is_file() and not (repair_location / "repair.json").exists()
            and not os.path.lexists(root / workspace / "candidates" / repair_location.name)):
        repair_location = pipeline.reserve("repair", "repair", fresh=True)
    candidate = pipeline.stage("repair", repair_location, "repair.json", repair, replace_interrupted=True)
    if candidate["status"] != "APPLIED":
        return "HELD", candidate.get("error", "REPAIR_REJECTED"), 1
    result = pipeline.verify_regression(candidate["repair_id"], workspace, prepare_baseline)
    return regression_result(result)


def evaluated(verdict, reason=None):
    return verdict, reason or "EVALUATION_COMPLETE", 0 if verdict in {"PASS", "SKIPPED"} else 2 if verdict == "ERROR" else 1


def regression_result(result):
    if result["status"] == "VERIFIED":
        return "PENDING_APPROVAL", "REGRESSION_VERIFIED", 0
    if result["status"] == "ERROR":
        return "ERROR", result["error"], 2
    return "HELD", "REGRESSION_NOT_VERIFIED", 1
