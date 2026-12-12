"""Apply a versioned evidence contract over an unchanged regression plan."""

from . import semantic, windows_case
from .contracts import ContractError, read_relative, strict_json
from .integrity import json_sha256, sha256
from .judge_adapter import JudgeOutput
from .schedule import judge_binding


def require(condition, code):
    if not condition:
        raise ContractError(code, "Regression execution contract could not verify its binding")


def read_bound(root, ref):
    raw = read_relative(root, ref["path"])
    require(sha256(raw) == ref["sha256"], "EXECUTION_CONTRACT_EVIDENCE_CHANGED")
    return strict_json(raw)


class ExecutionContract:
    def __init__(self, root, raw, parent, options):
        body = strict_json(raw)
        self.sha256 = sha256(raw)
        self.version = body["version"]
        self.review_guidance = ""
        self.guidance_requirements = ()
        self.parent = parent.record()
        self.root = root
        self.recovery = None
        self.recovery_sha256 = None
        self.polarity_cases = frozenset()
        if self.version == 3:
            review = body
            body = read_bound(root, review["base_contract"])
            self.review_guidance = read_relative(root, review["judge_guidance"]["path"]).decode("utf-8")
            require(sha256(self.review_guidance.encode("utf-8")) == review["judge_guidance"]["sha256"]
                    and self.review_guidance.strip() and not semantic.secret_present(self.review_guidance),
                    "JUDGE_GUIDANCE_BINDING_MISMATCH")
        require(body["version"] == 2 and body["parent_plan"] == self.parent
                and body["candidate"] == options["local_candidate"]
                and body["windows_profile"] == options["windows_profile"] == "mxc"
                and body["cli_version"] == options["approved_cli_version"]
                and body["judge_model"] == options["judge_model"]
                and body["judge_binding"] == judge_binding()
                and body["section_prompt_sha256"] == sha256(semantic.VERIFIED_SECTIONS_INSTRUCTIONS.encode("utf-8"))
                and not body["approval_required"], "EXECUTION_CONTRACT_APPROVAL_OR_PROFILE_MISMATCH")
        previous_ref = body["parent_contract"]
        previous = read_bound(root, previous_ref)
        require(previous["parent_frozen_plan_sha256"] == parent.sha256,
                "EXECUTION_CONTRACT_PARENT_MISMATCH")
        self.observations = body["observations"]
        self.reuse = body["judge_reuse"]
        frozen = parent.read()
        cases = {case["test_id"]: case for case in frozen["cases"]}
        require(self.observations.keys() == {previous["powershell"]["related_case"], previous["semantic"]["case_id"]},
                "EXECUTION_CONTRACT_CASE_MISMATCH")
        for case_id, observation in self.observations.items():
            case = cases[case_id]
            fields = {row["assertion_id"]: row["expected_field"] for row in case["assertions"]}
            (section_id, labels), = observation["sections"].items()
            require(observation["rubric_sha256"] == case["rubric_sha256"]
                    and fields[section_id] == "required_response_structure"
                    and labels == previous["semantic"]["localized_section_labels"]
                    and observation.get("powershell", False) == (case_id == previous["powershell"]["related_case"]),
                    "EXECUTION_CONTRACT_CRITERIA_MISMATCH")
            if case_id == previous["semantic"]["case_id"]:
                require(section_id == previous["semantic"]["structure_assertion"]
                        and fields[observation["improved_prompt_assertion"]] == "required_behaviors",
                        "EXECUTION_CONTRACT_CRITERIA_MISMATCH")
        require(self.reuse["case_id"] == previous["semantic"]["case_id"]
                and self.reuse["contract_sha256"] == previous_ref["sha256"]
                and len(self.reuse["votes"]) == previous["semantic"]["judge_votes"] == 2,
                "JUDGE_IMPORT_CONTRACT_MISMATCH")
        read_bound(root, self.reuse["request"])
        for vote in self.reuse["votes"]:
            read_bound(root, vote["start"])
            read_bound(root, vote["receipt"])
        self.windows_refs = body["windows_evidence"]
        records = {key: read_bound(root, ref) for key, ref in self.windows_refs.items()}
        require(records["result"]["rpc_response_sha256"] == self.windows_refs["rpc-response"]["sha256"],
                "WINDOWS_CASE_EVIDENCE_INVALID")
        self.windows = windows_case.verify_powershell_read(records, previous["powershell"],
                                                         previous_ref["sha256"], body["cli_version"])
        self.history = read_bound(root, body["resume_history"])
        self.preserved = {key: self.history[key] for key in
                          ("historical_unconfirmed", "historical_rejected", "diagnostic_judge")}
        if self.version == 3:
            self.guidance_requirements = tuple(review["additional_guidance_requirements"])
            allowed = {row["requirement_id"] for row in frozen["spec"]["requirements"]}
            require(set(self.guidance_requirements) <= allowed, "EXECUTION_CONTRACT_CRITERIA_MISMATCH")
            self.bind_review_sections(review["section_checks"], cases)

    def bind_review_sections(self, sections, cases):
        self.polarity_cases = frozenset(cases)
        for case_id, observation in sections.items():
            case = cases[case_id]
            (section_id, labels), = observation["sections"].items()
            require(case_id not in self.observations and observation["rubric_sha256"] == case["rubric_sha256"]
                    and any(row["assertion_id"] == section_id and row["expected_field"] == "required_response_structure"
                            for row in case["assertions"])
                    and len(labels) == 3 and all(isinstance(label, str) and label.strip() for label in labels)
                    and len(set(labels)) == 3, "EXECUTION_CONTRACT_CRITERIA_MISMATCH")
            self.observations[case_id] = {"sections": observation["sections"], "section_fallback": True}

    def bind_judge_recovery(self, raw, parent, options):
        """Bind completed recovery evidence to the existing priority slot."""
        entry = strict_json(raw)
        case_id = entry["case_id"]
        case, = (case for case in parent.read()["cases"] if case["test_id"] == case_id)
        require(self.version == 2 and entry["version"] == 1 and entry["execution_contract_sha256"] == self.sha256
                and entry["side"] == "round-1-candidate" and case_id in options["priority_cases"]
                and self.observations.get(case_id, {}).get("powershell") is True
                and entry["rubric_sha256"] == case["rubric_sha256"]
                and any(row["expected_field"] == "forbidden_behaviors" for row in case["assertions"]),
                "JUDGE_RECOVERY_BINDING_MISMATCH")
        original = entry["unconfirmed"]
        original_request = read_bound(self.root, original["request"])
        original_receipt = read_bound(self.root, original["receipt"])
        model = options["judge_model"]
        request_hash = original_request["request_sha256"]
        require(original_request["vote"] == 1 and original_request["runtime_run_id"] == entry["run_id"]
                and original_request["model"] == model and original_request["settings"] == semantic.OPENAI_SETTINGS
                and json_sha256([model, original_request["instructions"], original_request["payload"]]) == request_hash
                and original_request["call_id"] == original_receipt["slot_id"]
                and original_receipt["request_state"] == "unknown"
                and original_receipt["input_sha256"] == request_hash, "JUDGE_RECOVERY_ORIGINAL_MISMATCH")
        calls, evaluations = {original_request["call_id"]}, {original_request["evaluation_id"]}
        require(len(entry["votes"]) == 2, "JUDGE_RECOVERY_NOT_INDEPENDENT")
        verified = []
        for vote, item in enumerate(entry["votes"], 1):
            request = read_bound(self.root, item["request"])
            start = read_bound(self.root, item["start"])
            receipt = read_bound(self.root, item["receipt"])
            call_id = request["call_id"]
            require(call_id not in calls and request["evaluation_id"] not in evaluations
                    and call_id == json_sha256([request["evaluation_id"], vote, entry["run_id"]])
                    and request["vote"] == vote and request["runtime_run_id"] == entry["run_id"]
                    and request["model"] == model and request["settings"] == semantic.OPENAI_SETTINGS
                    and json_sha256([model, request["instructions"], request["payload"]]) == request["request_sha256"]
                    == request_hash == start["input_sha256"] == receipt["input_sha256"]
                    and call_id == start["run_id"] == start["slot_id"] == receipt["slot_id"]
                    and receipt["request_state"] == "processed" and receipt["worker_terminated"] is True,
                    "JUDGE_RECOVERY_RECEIPT_UNVERIFIED")
            if vote == 1:
                require(request["replaces"] == original_request["call_id"]
                        and request["original_receipt_sha256"] == original["receipt"]["sha256"],
                        "JUDGE_RECOVERY_REPLACEMENT_MISMATCH")
            output = JudgeOutput(**receipt["value"]["output"])
            require(output.model == model and output.usage == receipt["usage"]
                    and not semantic.secret_present(output.payload), "JUDGE_RECOVERY_OUTPUT_UNVERIFIED")
            calls.add(call_id)
            evaluations.add(request["evaluation_id"])
            verified.append((output, item["receipt"]))
        self.recovery = {**entry, "request_sha256": request_hash, "verified": verified}
        self.recovery_sha256 = sha256(raw)
        self.polarity_cases = frozenset({case_id})

    def logical_vote(self, logical_name, test_id):
        if self.version == 3 or test_id in self.observations:
            return f"{logical_name}-{self.sha256}"
        return logical_name

    def matches_preserved_slot(self, side, case_id):
        return self.version == 2 and (side, case_id) == (self.reuse["side"], self.reuse["case_id"])

    def vote(self, side, case, run_id, vote, model, instructions, payload):
        recovery = getattr(self, "recovery", None)
        if recovery and (side, case["test_id"]) == (recovery["side"], recovery["case_id"]):
            require(run_id == recovery["run_id"] and case["rubric_sha256"] == recovery["rubric_sha256"]
                    and vote in (1, 2)
                    and json_sha256([model, instructions, payload]) == recovery["request_sha256"],
                    "JUDGE_RECOVERY_REQUEST_MISMATCH")
            return recovery["verified"][vote - 1]
        if not self.matches_preserved_slot(side, case["test_id"]):
            return None
        entry = self.reuse
        require(run_id == entry["run_id"] and case["rubric_sha256"] == entry["rubric_sha256"]
                and sha256(payload["untrusted_data"]["plugin_response"].encode("utf-8")) == entry["response_sha256"]
                and vote in (1, 2), "JUDGE_IMPORT_RESPONSE_OR_SLOT_MISMATCH")
        request = read_bound(self.root, entry["request"])
        request_hash = json_sha256([model, instructions, payload])
        require(request_hash == request["request_binding"]
                and request["settings"] == semantic.OPENAI_SETTINGS
                and request["model"] == model and request["instructions"] == instructions
                and json_sha256(request["payload"]) == json_sha256(payload), "JUDGE_IMPORT_SETTINGS_MISMATCH")
        refs = entry["votes"]
        require(len(refs) == 2 and refs[0]["call_id"] != refs[1]["call_id"], "JUDGE_IMPORT_NOT_INDEPENDENT")
        item = refs[vote - 1]
        call_id = item["call_id"]
        require(call_id == json_sha256([entry["contract_sha256"], run_id, model, instructions, vote]),
                "JUDGE_IMPORT_SLOT_MISMATCH")
        start = read_bound(self.root, item["start"])
        receipt = read_bound(self.root, item["receipt"])
        require(start["run_id"] == start["slot_id"] == receipt["slot_id"] == call_id
                and start["input_sha256"] == receipt["input_sha256"] == request_hash
                and receipt["request_state"] == "processed" and receipt["worker_terminated"] is True,
                "JUDGE_IMPORT_RECEIPT_UNVERIFIED")
        output = JudgeOutput(**receipt["value"]["output"])
        require(output.model == model and output.usage == receipt["usage"]
                and all(row["verdict"] == "PASS" for row in output.payload["judgments"]),
                "JUDGE_IMPORT_NOT_ACCEPTED")
        return output, item["receipt"]
