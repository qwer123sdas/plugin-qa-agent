"""Validate preserved paired regression evidence without rewriting its source files."""

from dataclasses import asdict
from pathlib import Path
import stat

from . import attempt_evidence, semantic, unified
from .contracts import strict_json, verify_request
from .historical import EvidenceRef
from .integrity import checked_path, json_sha256, read_regular, sha256
from .judge_adapter import JudgeOutput, OPENAI_SETTINGS


def need(predicate, reason):
    if not predicate:
        raise ValueError(reason)


def reference(root, value, kind, suffix):
    ref = EvidenceRef(**value)
    need(ref.kind == kind and ref.path == f"metadata/{ref.run_id}/{suffix}" and ref.byte_range is None,
         "REPORT_REFERENCE_MISMATCH")
    return strict_json(ref.resolve(root))


def judge_receipt(root, directory, slot, attempts, model, request_hash):
    """Reuse an independent provider response only for an identical Judge request."""
    for attempt in attempts:
        receipt_path = directory / f"judge-{attempt}-receipt.json"
        start_path = directory / f"judge-{attempt}-start.json"
        if not receipt_path.is_file():
            need(not start_path.exists(), "ARCHIVED_JUDGE_OUTCOME_UNCONFIRMED")
            return None
        ref, raw = EvidenceRef.capture(root, attempt, "judge-receipt", receipt_path.relative_to(root).as_posix())
        receipt = strict_json(raw)
        start = strict_json(read_regular(start_path))
        need(start["kind"] == "judge" and start["run_id"] == attempt
             and start["slot_id"] == receipt["slot_id"] == slot
             and start["input_sha256"] == receipt["input_sha256"], "ARCHIVED_JUDGE_RECEIPT_MISMATCH")
        if receipt["input_sha256"] != request_hash:
            return None
        if receipt["request_state"] == "unknown" or receipt["worker_terminated"] is not True:
            raise ValueError("ARCHIVED_JUDGE_OUTCOME_UNCONFIRMED")
        if receipt["request_state"] == "rejected" and receipt["value"].get("http_status") == 429:
            continue
        if receipt["request_state"] != "processed" or "output" not in receipt["value"]:
            return None
        output = JudgeOutput(**receipt["value"]["output"])
        need(output.model == model and output.usage == receipt["usage"]
             and not semantic.secret_present(output.payload), "ARCHIVED_JUDGE_OUTPUT_MISMATCH")
        return output, asdict(ref)
    return None


class PreservedSide:
    def __init__(self, root, pair, number, side, plan, model):
        self.root = Path(root)
        self.number = number
        self.side = side
        self.batch_ref = pair["batch"]
        self.batch = reference(root, self.batch_ref, "batch", "batch.json")
        self.batch_id = self.batch["batch_id"]
        need(self.batch_id == pair["batch_id"] == self.batch_ref["run_id"], "BATCH_ID_MISMATCH")
        self.plan = plan
        self.model = model
        self.evaluations = []
        self.evaluation_errors = []
        self.links = pair["evaluations"]
        need(len(self.links) <= 2 and len({item["report"]["run_id"] for item in self.links}) == len(self.links),
             "JUDGE_VOTES_NOT_INDEPENDENT")
        previous = None
        for link in self.links:
            try:
                report = reference(root, link["report"], "evaluation", "evaluation.json")
                need(report["evaluation_id"] == link["report"]["run_id"] == link["evaluation_id"]
                     and report["batch"] == self.batch_ref and report["batch_id"] == self.batch_id
                     and report["previous_evaluation_id"] == previous, "EVALUATION_REFERENCE_MISMATCH")
            except (OSError, ValueError, TypeError, KeyError) as error:
                report = None
                self.evaluation_errors.append(str(error))
            self.evaluations.append(report)
            previous = link["evaluation_id"]

    def runtime(self, request, *, telemetry, runtime_model=None):
        verify_request(request)
        need(self.batch["plan_ref"] == self.plan == request.plan_ref.record()
             and self.batch["target_id"] == request.target_id, "RUNTIME_PLAN_MISMATCH")
        rows = [row for row in self.batch["cases"] if row["test_id"] == request.test_id]
        need(len(rows) == 1, "RUNTIME_CASE_MISMATCH")
        case = rows[0]
        need(len(case["attempts"]) == 1, "RUNTIME_ATTEMPT_CHAIN_UNSUPPORTED")
        attempt = case["attempts"][0]
        run_id = semantic.artifact_id(attempt["run_id"])
        ref, raw, evidence, _, action_refs = semantic.response_evidence(
            self.root, self.batch_id, self.plan, request.test_id, run_id,
            attempt.get("step6_verdict", attempt["verdict"]),
        )
        index = strict_json(EvidenceRef(**evidence["index"]).resolve(self.root))
        directory = f"metadata/{run_id}"
        def artifact(kind, name):
            return strict_json(semantic.index_ref(index, run_id, kind, f"{directory}/{name}", self.root)[1])

        profile = artifact("profile", "run-profile.json")
        required = attempt_evidence.profile(request, run_id, telemetry)["settings_sha256"]
        need(profile["settings_sha256"] == json_sha256(profile["settings"]) == required, "RUNTIME_SETTINGS_MISMATCH")
        inputs = request.prepared_inputs
        before = artifact("integrity_before", "integrity-before.json")
        need(before["project"]["source"]["sha256"] == before["source_acquisition_sha256"] == request.source_hash
             and before["project"]["workspace_skill"]["files"] == {k: list(v) for k, v in request.skill_manifest.items()},
             "RUNTIME_PLUGIN_OR_SKILL_MISMATCH")
        frozen = next(row for row in request.plan_ref.read()["cases"] if row["test_id"] == request.test_id)
        need(frozen["input_sha256"] == inputs.input_sha256 == before["case"]["input_sha256"]
             and frozen["expected_sha256"] == inputs.expected_sha256 == before["case"]["expected_sha256"],
             "RUNTIME_INPUT_OR_EXPECTATION_MISMATCH")
        metadata = strict_json(read_regular(checked_path(self.root, f"{directory}/run_metadata.json", stat.S_ISREG)))
        settings = profile["settings"]
        need(metadata["plan_ref"] == self.plan and metadata["run_id"] == run_id
             and metadata["test_id"] == request.test_id and metadata["batch_id"] == self.batch_id
             and metadata["turn_completed"] is True and metadata["termination_confirmed"] is True
             and metadata["source_sha256"] == request.source_hash
             and metadata["stdin_sha256"] == sha256(request.prompt.encode("utf-8"))
             and metadata["codex_cli_version"] == index["result"]["observed_cli_version"] == request.verified_version
             and metadata["sandbox_mode_requested"] == settings["sandbox"]
             and semantic.valid_model(metadata["observed_model"])
             and metadata["observed_model"] == index["result"]["observed_model"]
             and (runtime_model is None or metadata["observed_model"] == runtime_model),
             "RUNTIME_METADATA_MISMATCH")
        argv = metadata["command"]
        if "command_sha256" in index["result"]:
            need(index["result"]["command_sha256"] == json_sha256(argv)
                 and index["result"]["windows_execution_profile"] == metadata["windows_execution_profile"],
                 "RUNTIME_ARGV_MISMATCH")
        pairs = list(zip(argv, argv[1:]))
        need([value for flag, value in pairs if flag == "--sandbox"] == ["read-only"]
             and [v for flag, v in pairs if flag == "-c" and v.startswith("approval_policy=")] == ['approval_policy="never"']
             and [v for flag, v in pairs if flag == "-c" and v.startswith("windows.sandbox=")] ==
             ([] if settings["windows_sandbox"] == "NOT_APPLICABLE" else
              [f'windows.sandbox="{settings["windows_sandbox"]}"'])
             and not {"--yolo", "--dangerously-bypass-approvals-and-sandbox", "--full-auto"} & set(argv),
             "RUNTIME_ARGV_MISMATCH")
        for kind in attempt_evidence.REQUIRED_REFS:
            pinned = dict(index["refs"][kind])
            pinned.pop("verification_status", None)
            linked = EvidenceRef(**pinned)
            need(linked.run_id == run_id and linked.kind == kind and linked.byte_range is None,
                 "RUNTIME_EVIDENCE_REFERENCE_MISMATCH")
            linked.resolve(self.root)
        return {"case": case, "run_id": run_id, "raw": raw, "response": asdict(ref), "evidence": evidence,
                "actions": action_refs, "archive": str(self.root),
                "batch": self.batch_ref, "round": self.number, "side": self.side}

    def judge(self, request, runtime, vote, input_hash):
        session = self.evaluations[vote - 1]
        need(session is not None, "JUDGE_REPORT_UNAVAILABLE")
        frozen = next(case for case in request.plan_ref.read()["cases"] if case["test_id"] == request.test_id)
        expected = {"plan_ref": self.plan, "target_id": request.target_id, "requested_model": self.model,
                    "adapter": "openai", "judge_settings": OPENAI_SETTINGS,
                    "decision_policy_version": unified.POLICY_VERSION, "rubric_version": semantic.RUBRIC_VERSION,
                    "prompt_version": semantic.PROMPT_VERSION, "prompt_sha256": sha256(semantic.INSTRUCTIONS.encode()),
                    "quality_rubric_sha256": json_sha256(semantic.QUALITY_RUBRIC),
                    "output_schema_sha256": json_sha256(semantic.JUDGMENT_SCHEMA)}
        need(all(session.get(key) == value for key, value in expected.items()), "JUDGE_SETTINGS_MISMATCH")
        case, = [row for row in session["cases"] if row["test_id"] == request.test_id]
        final, = case["attempts"]
        record = final["semantic"]
        need(record and record["judge_status"] == "COMPLETED", "JUDGE_NOT_COMPLETED")
        evidence = {**runtime["evidence"], "response": runtime["response"]}
        need(record["evidence"] == evidence and record["evidence_sha256"] == json_sha256(evidence)
             and record["run_id"] == final["run_id"] == runtime["run_id"]
             and record["rubric_sha256"] == frozen["rubric_sha256"]
             and record["judge_input_sha256"] == input_hash
             and record["observed_model"] == self.model, "JUDGE_RUNTIME_BINDING_MISMATCH")
        judgments = []
        for item in record["criteria"] + record["quality_criteria"]:
            if not item.get("rationale"):
                continue  # Locally unavailable criteria were excluded from the request.
            need(item["reason_code"] not in ("CITATION_UNVERIFIABLE",), "JUDGE_CITATION_UNVERIFIABLE")
            verdicts = [entry["verdict"] for entry in item["votes"] if entry["evaluation_id"] == session["evaluation_id"]]
            verdict = verdicts[0] if len(verdicts) == 1 else item["verdict"]
            quotes, ids = [], []
            for value in item["citations"]:
                ref = EvidenceRef(**value)
                start, end = ref.byte_range
                need({**value, "byte_range": None} == runtime["response"], "JUDGE_QUOTE_REFERENCE_MISMATCH")
                quotes.append(ref.resolve(self.root).decode("utf-8"))
                need(quotes[-1].encode() == runtime["raw"][start:end], "JUDGE_QUOTE_MISMATCH")
            for value in item["execution_citations"]:
                matches = [key for key, ref in runtime["actions"].items()
                           if json_sha256(asdict(ref)) == json_sha256(value)]
                need(len(matches) == 1, "JUDGE_EVENT_REFERENCE_MISMATCH")
                EvidenceRef(**value).resolve(self.root)
                ids.extend(matches)
            judgments.append({"assertion_id": item["assertion_id"], "verdict": verdict, "rationale": item["rationale"],
                              "quotes": quotes, "execution_evidence_ids": ids})
        return JudgeOutput({"judgments": judgments}, record["observed_model"], record["judge_usage"])


def load(report_path, raw, requests, model, number, side):
    need(1 <= number <= 2 and side in ("baseline", "candidate"), "INVALID_REGRESSION_SLOT")
    report = strict_json(raw)
    need(report.get("model", report.get("requested_judge_model")) == model
         and len(report["rounds"]) == 2, "REGRESSION_BINDING_MISMATCH")
    batch_ids = [pair[label]["batch_id"] for pair in report["rounds"] for label in ("baseline", "candidate")]
    need(len(set(batch_ids)) == 4, "REGRESSION_BATCH_REUSED")
    parent = report_path.parent
    archive = (parent.parent.parent if parent.parent.name == "metadata" and parent.name.startswith("regression-")
               else checked_path(parent, "artifacts", stat.S_ISDIR))
    return PreservedSide(archive, report["rounds"][number - 1][side], number, side,
                         requests[0].plan_ref.record(), model)
