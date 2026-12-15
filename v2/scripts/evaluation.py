"""Verify the V2 Runtime, rules and Judge evidence collected by a trusted broker."""

from dataclasses import asdict, replace

from runners.contracts import strict_json
from runners.historical import EvidenceRef
from runners.integrity import json_sha256, sha256
from runners.section_evidence import section_labels
from runners.unified import evaluate_rules as evaluate_runtime_rules, runtime_verdict

from v2.contracts import require, require_fields
from v2.loop_decisions import unresolved_disagreements
from v2.state import encoded


def artifact(artifacts, kind, value):
    return artifacts.capture(kind, encoded(value).encode())


def outcome(request, event, kind, ref, evidence, *, verdict=None, facts=(), identity=None):
    from v2.core import VerifiedOutcome

    result = {k: request[k] for k in ("schema_version", "task_id", "command_id", "command_revision", "binding_sha256")}
    result.update(revision=1, recorded_at=request["requested_at"], status="COMPLETED",
                  decision={"code": event, "evidence_refs": evidence}, outputs={kind: ref},
                  evidence_refs=evidence, attempt_refs=[], child_task_ids=[],
                  usage={"tokens": 0, "cost_microusd": "NOT_OBSERVABLE"})
    if verdict is not None:
        result["verdict"] = verdict
    return VerifiedOutcome(event, result, frozenset(facts), identity)


def plan_case(artifacts, plan_ref, test_id):
    plan = artifacts.read_json(plan_ref)
    artifacts.verify_references(plan["frozen_inputs"])
    cases = [case for case in plan["cases"] if case["test_id"] == test_id]
    require(len(cases) == 1, "BINDING_CHANGED")
    case = cases[0]
    line = artifacts.read(plan["frozen_inputs"]["dataset_ref"]).splitlines()[case["dataset_line"] - 1]
    row = strict_json(line)
    require(row["test_id"] == test_id and sha256(row["input"].encode()) == case["input_sha256"]
            and json_sha256(row["expected"]) == case["expected_sha256"]
            and json_sha256(case["assertions"]) == case["rubric_sha256"], "PLAN_CHANGED")
    requirements = {r["requirement_id"]: r for r in plan["spec"]["requirements"]}
    return plan, case, row, requirements


def receipt_input(artifacts, attempt, kind):
    refs = [ref for ref in attempt["receipt"]["evidence_refs"] if ref["kind"] == kind]
    require(len(refs) == 1, "EVIDENCE_UNAVAILABLE")
    return refs[0], artifacts.read_json(refs[0])


def runtime_case(artifacts, plan_ref, observation):
    require_fields(observation, ("index_ref", "batch_ref"))
    index_ref, batch_ref = observation["index_ref"], observation["batch_ref"]
    require(index_ref["root_id"] == batch_ref["root_id"] != "v2-artifacts", "REFERENCE_MISMATCH")
    root = artifacts.roots[index_ref["root_id"]]
    index, batch = artifacts.read_json(index_ref), artifacts.read_json(batch_ref)
    matches = [(c, a, i) for c in batch["cases"] for i, a in enumerate(c["attempts"], 1)
               if a["run_id"] == index["run_id"]]
    require(len(matches) == 1, "BINDING_CHANGED")
    c, attempt, number = matches[0]
    plan, case, row, requirements = plan_case(artifacts, plan_ref, c["test_id"])
    profile = artifacts.read_json(plan["frozen_inputs"]["runtime_profile_ref"])
    require(batch_ref["root_id"] == profile["runtime_root_id"], "BINDING_CHANGED")
    legacy_ref = profile["execution_plan_ref"]
    legacy = artifacts.read_json(legacy_ref)
    require(legacy["source_sha256"] == plan["source_sha256"] and legacy["source_metadata_sha256"] == plan["source_metadata_sha256"],
            "PLAN_CHANGED")
    legacy_case = next((item for item in legacy["cases"] if item["test_id"] == c["test_id"]), None)
    require(legacy_case is not None and all(legacy_case[key] == case[key] for key in (
        "input_sha256", "expected_sha256", "rubric_sha256", "assertions", "kind", "requirement_ids",
    )), "PLAN_CHANGED")
    binding = {key: attempt[key] for key in ("first_run_id", "previous_run_id")}
    binding.update(attempt=number, batch_id=batch["batch_id"],
                   plan_ref={"schema_version": 1, "plan_id": "plan-" + json_sha256(legacy), "sha256": legacy_ref["sha256"]})
    require(index_ref["path"] == f'metadata/{index["run_id"]}/evidence-index.json', "BINDING_CHANGED")
    result = evaluate_runtime_rules(root, plan["target_id"], row, case, requirements, index["run_id"], binding)
    require(runtime_verdict(result) == "PASS", "EVIDENCE_UNAVAILABLE", "Runtime completion and evidence gates must pass")
    for key in ("events", "response"):
        fields = {k: v for k, v in index["refs"][key].items() if k != "verification_status"}
        require(fields["run_id"] == index["run_id"], "BINDING_CHANGED")
        EvidenceRef(**fields).resolve(root)
    return plan, case, row, requirements, index, result


def verify_runtime(request, _submission, attempts, artifacts):
    inputs = request["inputs"]
    require("candidate_ref" not in inputs, "CAPABILITY_UNAVAILABLE", "Candidate Runtime needs a candidate-bound verifier")
    found = {}
    for attempt in attempts:
        if attempt["receipt"]["request_state"] != "processed":
            continue
        ref, observation = receipt_input(artifacts, attempt, "runtime_observation")
        plan, case, _, _, index, _ = runtime_case(artifacts, inputs["plan_ref"], observation)
        require(plan["plan_id"] == inputs["plan_id"] and plan["frozen_inputs"]["runtime_profile_ref"] == inputs["runtime_profile_ref"]
                and case["test_id"] == attempt["logical_slot"] and case["test_id"] not in found, "BINDING_CHANGED")
        found[case["test_id"]] = {"run_id": index["run_id"], "observation_ref": ref}
    require(found.keys() == set(inputs["cases"]), "EVIDENCE_UNAVAILABLE")
    ref = artifact(artifacts, "batch", {"plan_ref": inputs["plan_ref"], "cases": found})
    return outcome(request, "BATCH_RECORDED", "batch_ref", ref, [r["observation_ref"] for r in found.values()],
                   facts={"verified_runtime_batch"})


def verify_rules(request, _submission, attempts, artifacts):
    require(not attempts, "UNVERIFIED_OUTCOME")
    inputs = request["inputs"]
    runtime_ref = inputs["evidence_index_ref"]
    observation = artifacts.read_json(runtime_ref)
    _, case, _, requirements, index, result = runtime_case(artifacts, inputs["plan_ref"], observation)
    require((case["test_id"], index["run_id"]) == (inputs["test_id"], inputs["run_id"]), "BINDING_CHANGED")
    if "review_ref" in inputs:
        review = artifacts.read_json(inputs["review_ref"])
        require(review["plan_ref"] == inputs["plan_ref"] and set(review["disagreements"]) == {case["test_id"]},
                "BINDING_CHANGED")
        vote_refs = review["votes"]
        votes = [artifacts.read_json(ref) for ref in vote_refs]
        require(all(v["run_id"] == index["run_id"] for v in votes)
                and unresolved_disagreements(votes) == review["disagreements"][case["test_id"]], "EVIDENCE_CHANGED")
        root = artifacts.roots[observation["index_ref"]["root_id"]]
        for vote in votes:
            for row in vote["rows"]:
                for citation in (*row["citations"], *row["execution_citations"]):
                    EvidenceRef(**citation).resolve(root)
        ref = artifact(artifacts, "rules", {"review_ref": inputs["review_ref"], "runtime": runtime_ref,
                                           "result": "INCONCLUSIVE", "votes": vote_refs})
        return outcome(request, "RESOLUTION_EXHAUSTED", "rules_ref", ref,
                       [runtime_ref, inputs["review_ref"], *vote_refs], verdict="INCONCLUSIVE")
    event = "RULES_NEED_JUDGE" if any(requirements[a["requirement_id"]]["observation"] == "semantic"
                                      for a in case["assertions"]) else "RULES_READY_COMBINE"
    ref = artifact(artifacts, "rules", {"plan_ref": inputs["plan_ref"], "runtime": runtime_ref,
                                       "test_id": case["test_id"], "run_id": index["run_id"], "verdict": result["verdict"],
                                       "rules": result})
    return outcome(request, event, "rules_ref", ref, [runtime_ref], facts={"verified_rules"})


def project_sections(raw, binding, case, criteria):
    require(isinstance(binding, dict) and binding.get("rubric_sha256") == case["rubric_sha256"],
            "PLAN_CHANGED")
    sections = binding.get("sections")
    require(isinstance(sections, dict) and bool(sections), "INVALID_FIELDS")
    checks = []
    for ident, labels in sections.items():
        require(ident in criteria and criteria[ident]["expected_field"] == "required_response_structure",
                "BINDING_CHANGED")
        require(isinstance(labels, list) and bool(labels) and all(isinstance(label, str) and label for label in labels),
                "INVALID_FIELDS")
        found = section_labels(raw, labels)
        observed = [label for label, _ in found]
        checks.append({"assertion_id": ident, "observed_labels": observed, "expected_labels": labels,
                       "byte_ranges": [list(span) for _, span in found], "verdict": "PASS" if observed == labels else "FAIL"})
    return checks


def judge_packet(artifacts, inputs):
    from runners.judge_rubric import QUALITY_RUBRIC
    from runners.semantic import execution_evidence

    contract = artifacts.read_json(inputs["execution_contract_ref"])
    require_fields(contract, ("plan_ref", "runtime", "judge_profile_ref", "slot"), ("section_contract_ref",))
    require(all(contract[k] == inputs[k] for k in ("plan_ref", "judge_profile_ref", "slot")), "BINDING_CHANGED")
    runtime = artifacts.read_json(contract["runtime"])
    plan, case, row, requirements, index, _ = runtime_case(artifacts, inputs["plan_ref"], runtime)
    require((case["test_id"], index["run_id"]) == (inputs["test_id"], inputs["run_id"]), "BINDING_CHANGED")
    root = artifacts.roots[runtime["index_ref"]["root_id"]]
    response_ref, event_ref = (EvidenceRef(**{k: v for k, v in index["refs"][key].items() if k != "verification_status"})
                               for key in ("response", "events"))
    raw = response_ref.resolve(root)
    require(raw == artifacts.read(inputs["response_ref"]), "EVIDENCE_CHANGED")
    registration = artifacts.read_json(plan["frozen_inputs"]["registration_ref"])
    root_id = plan["frozen_inputs"]["dataset_ref"]["root_id"]
    guidance = {}
    for key in case["requirement_ids"]:
        item = requirements[key]
        source = item["source"]
        prefix = registration["source"] + "/"
        path = source["path"]
        require(path.startswith(prefix), "BINDING_CHANGED")
        entry = next(f for f in registration["files"] if f["path"] == path[len(prefix):])
        raw_source = artifacts.read({"root_id": root_id, "path": path, "kind": "source", "sha256": source["sha256"],
                                     "size_bytes": entry["size_bytes"]})
        guidance[key] = {k: item[k] for k in ("statement", "level", "conditions") if k in item}
        guidance[key]["source_excerpt"] = "\n".join(raw_source.decode().splitlines()[source["first_line"]-1:source["last_line"]])
    criteria = {a["assertion_id"]: a | {"expected": row["expected"][a["expected_field"]],
                                       "requirement": requirements[a["requirement_id"]]}
                for a in case["assertions"] if requirements[a["requirement_id"]]["observation"] == "semantic"}
    require(all("rubric" in criterion for criterion in criteria.values()), "EVIDENCE_UNAVAILABLE")
    profile = artifacts.read_json(inputs["judge_profile_ref"])
    section_ref = contract.get("section_contract_ref")
    require((section_ref is not None) == (profile["variant"] == "verified_sections"), "PROFILE_MISMATCH")
    checks = []
    if section_ref is not None:
        section_contract = artifacts.read_json(section_ref)
        checks = project_sections(raw, section_contract.get("observations", {}).get(case["test_id"]), case, criteria)
        checked_ids = {check["assertion_id"] for check in checks}
        criteria = {ident: criterion for ident, criterion in criteria.items()
                    if ident not in checked_ids}
    skill, = {requirements[k]["skill_id"] for k in case["requirement_ids"]}
    actions, action_refs = execution_evidence(event_ref.resolve(root), event_ref, skill)
    payload = {"quality_criteria": QUALITY_RUBRIC, "criteria": [
        {k: r[k] for k in ("assertion_id", "requirement_id", "expected_field", "expected", "rubric")}
        for r in criteria.values()], "untrusted_data": {"case_input": row["input"], "plugin_guidance": guidance,
                                                        "plugin_response": raw.decode(), "observed_actions": actions}}
    if checks:
        payload["verified_case_checks"] = checks
    return (payload, criteria | {k: {"assertion_id": k} for k in QUALITY_RUBRIC}, raw, response_ref, action_refs)


def verify_judge(request, submission, attempts, artifacts):
    from runners.semantic import validate_judgments
    from v2.hosts.codex import CodexHostAdapter, _proposal, judge_handoff

    inputs = request["inputs"]
    payload, criteria, raw, response_ref, action_refs = judge_packet(artifacts, inputs)
    approved_context = {"schema_version": 1, "command_id": request["command_id"], "payload": payload}
    require(artifacts.read_json(inputs["manager_context_ref"]) == approved_context, "BINDING_CHANGED")
    processed = [a for a in attempts if a["receipt"]["request_state"] == "processed"]
    require(len(processed) == 1, "EVIDENCE_UNAVAILABLE")
    attempt = processed[0]
    ref, obs = receipt_input(artifacts, attempt, "judge_observation")
    proof = artifacts.read_json(attempt["receipt"]["prompt_observation_ref"])
    require_fields(obs, ("stdout_ref", "telemetry_ref", "exit_code", "termination_confirmed"))
    require(obs["exit_code"] == 0 and obs["termination_confirmed"] is True, "REQUEST_OUTCOME_UNCONFIRMED")
    instruction, ids = CodexHostAdapter._role(request["command_id"], inputs, payload, artifacts)
    handoff = judge_handoff(request, instruction, payload, ids)
    require(attempt["prompt_sha256"] == handoff.prompt_sha256
            and all(obs[key] == proof[key] for key in ("stdout_ref", "telemetry_ref")), "BINDING_CHANGED")
    log = artifacts.read(obs["stdout_ref"])
    telemetry = artifacts.read_json(obs["telemetry_ref"])
    require([e["prompt_sha256"] for e in telemetry if e.get("name") == "codex.user_prompt"] == [handoff.prompt_sha256],
            "BINDING_CHANGED")
    actual = _proposal(handoff, log)
    events = [strict_json(line) for line in log.splitlines() if line.strip()]
    threads = [event["thread_id"] for event in events if event["type"] == "thread.started"]
    execution_contract = artifacts.read_json(inputs["execution_contract_ref"])
    runtime = artifacts.read_json(execution_contract["runtime"])
    runtime_index = artifacts.read_json(runtime["index_ref"])
    trace = EvidenceRef(**{k: v for k, v in runtime_index["refs"]["events"].items() if k != "verification_status"})
    runtime_threads = {event["thread_id"] for line in trace.resolve(artifacts.roots[runtime["index_ref"]["root_id"]]).splitlines()
                       if (event := strict_json(line))["type"] == "thread.started"}
    require(len(threads) == len(runtime_threads) == 1 and threads[0] not in runtime_threads, "BINDING_CHANGED")
    require(actual == artifacts.read_json(submission["proposal_ref"]), "EVIDENCE_CHANGED")
    rows = list(validate_judgments(actual, criteria, response_ref, raw, action_refs))
    require(all(row["reason_code"] != "CITATION_UNVERIFIABLE" for row in rows), "JUDGE_OUTPUT_INVALID")
    vote = artifact(artifacts, "judgment", {"plan_ref": inputs["plan_ref"], "test_id": inputs["test_id"],
                                          "run_id": inputs["run_id"], "slot": inputs["slot"], "rows": rows,
                                          "judge_profile_ref": inputs["judge_profile_ref"], "thread_id": threads[0],
                                          "response": asdict(response_ref),
                                          "verified_case_checks": payload.get("verified_case_checks", []),
                                          "section_contract_ref": execution_contract.get("section_contract_ref")})
    return outcome(request, "JUDGE_RECORDED", "judgment_ref", vote, [ref, obs["stdout_ref"], obs["telemetry_ref"]],
                   facts={"verified_judgment"})


def verify_combination(request, _submission, attempts, artifacts):
    require(not attempts, "UNVERIFIED_OUTCOME")
    inputs = request["inputs"]
    plan = artifacts.read_json(inputs["plan_ref"])
    batch = artifacts.read_json(inputs["batch_ref"])
    require(batch["plan_ref"] == inputs["plan_ref"] and set(batch["cases"]) == {c["test_id"] for c in plan["cases"]},
            "EVIDENCE_UNAVAILABLE", "All cases in the approved plan must be covered")
    rules_by_case = {}
    for ref in inputs["rule_refs"]:
        row = artifacts.read_json(ref)
        test = row["test_id"]
        require(test in batch["cases"] and test not in rules_by_case and row["plan_ref"] == inputs["plan_ref"]
                and row["runtime"] == batch["cases"][test]["observation_ref"] and row["run_id"] == batch["cases"][test]["run_id"],
                "BINDING_CHANGED")
        rules_by_case[test] = row
    require(rules_by_case.keys() == batch["cases"].keys(), "EVIDENCE_UNAVAILABLE")
    votes_by_case = {}
    identities = set()
    for ref in inputs["judgment_refs"]:
        vote = artifacts.read_json(ref)
        test = vote["test_id"]
        key = (test, vote["slot"])
        require(test in batch["cases"] and key not in identities and vote["plan_ref"] == inputs["plan_ref"]
                and vote["run_id"] == batch["cases"][test]["run_id"], "BINDING_CHANGED")
        identities.add(key)
        votes_by_case.setdefault(test, []).append(vote)
    for votes in votes_by_case.values():
        first = votes[0]
        require(all(vote.get("section_contract_ref") == first.get("section_contract_ref")
                    and vote.get("verified_case_checks", []) == first.get("verified_case_checks", [])
                    for vote in votes), "BINDING_CHANGED")
    disagreements = {test: conflicts for test, votes in votes_by_case.items()
                     if (conflicts := unresolved_disagreements(votes))}
    evidence = [inputs["batch_ref"], *inputs["rule_refs"], *inputs["judgment_refs"]]
    if disagreements:
        require(len(disagreements) == 1, "CAPABILITY_UNAVAILABLE", "Multi-case Judge review needs separate review slots")
        test, = disagreements
        votes = votes_by_case[test]
        identity = json_sha256([votes[0]["response"]["sha256"], votes[0]["judge_profile_ref"], sorted(disagreements[test])])
        result = artifact(artifacts, "evaluation", {"plan_ref": inputs["plan_ref"], "disagreements": disagreements,
                                                   "votes": [ref for ref in inputs["judgment_refs"]
                                                             if artifacts.read_json(ref)["test_id"] == test]})
        return outcome(request, "VALID_DISAGREEMENT", "evaluation_ref", result, evidence, verdict="INCONCLUSIVE",
                       facts={"eligible_unreviewed_valid_disagreement", "verified_disagreement"}, identity=identity)
    statuses = {}
    required_failures = set()
    for test, rule in rules_by_case.items():
        _, case, _, requirements = plan_case(artifacts, inputs["plan_ref"], test)
        votes = votes_by_case.get(test, ())
        needs_judge = any(requirements[a["requirement_id"]]["observation"] == "semantic" for a in case["assertions"])
        results = [rule["verdict"], *(r["verdict"] for v in votes for r in v["rows"])]
        checks = votes[0].get("verified_case_checks", []) if votes else []
        results.extend(check["verdict"] for check in checks)
        required = {a["assertion_id"] for a in case["assertions"] if requirements[a["requirement_id"]]["level"] != "should"}
        required_failures.update((test, "semantic", r["assertion_id"]) for v in votes for r in v["rows"]
                                 if r["verdict"] == "FAIL" and r["assertion_id"] in required)
        required_failures.update((test, "deterministic", r["rule_id"]) for r in rule["rules"]["rule_results"]
                                 if r["required"] and r["status"] == "FAIL")
        required_failures.update((test, "deterministic", check["assertion_id"]) for check in checks
                                 if check["verdict"] == "FAIL" and check["assertion_id"] in required)
        if needs_judge and not votes:
            results.append("INCONCLUSIVE")
        statuses[test] = "FAIL" if "FAIL" in results else "PASS" if set(results) == {"PASS"} else "INCONCLUSIVE"
    verdict = "FAIL" if "FAIL" in statuses.values() else "PASS" if set(statuses.values()) == {"PASS"} else "INCONCLUSIVE"
    event = {"FAIL": "QA_CONFIRMED_FAIL", "PASS": "QA_PASS_NO_CANDIDATE", "INCONCLUSIVE": "QA_OTHER_RECORDED"}[verdict]
    result = artifact(artifacts, "evaluation", {"plan_ref": inputs["plan_ref"], "cases": statuses, "verdict": verdict,
                                                "required_failures": sorted(required_failures)})
    verified = outcome(request, event, "evaluation_ref", result, evidence, verdict=verdict)
    return replace(verified, required_failures=frozenset(required_failures))
