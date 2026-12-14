"""Exercise pipeline handoffs with genuine local Runtime children and a fixture Judge."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import run_qa
from runners import batch, preflight, schedule
from runners import codex_runner as runner
from runners.historical import EvidenceRef
from runners.integrity import file_manifest, json_sha256, sha256
from runners.journal import Journal, read
from runners.judge_adapter import JudgeError
from test_semantic import QUOTE, REFERENCE_INPUT, VERSION, cat_executable
import test_semantic


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qa-pipeline-")))
        for name in ("targets", "config", "source", "datasets", "workspace"):
            shutil.copytree(run_qa.ROOT / name, self.root / name)
        self.metadata = self.root / "source-metadata.json"
        shutil.copyfile(run_qa.ROOT / self.metadata.name, self.metadata)
        (self.root / "artifacts").mkdir()
        config = self.root / "config/qa-config.yaml"
        config.write_text(config.read_text().replace("0.174.0", VERSION))
        self.dataset = "datasets/prompt-coach/smoke.jsonl"
        self.source = "source/prompt-coach/skills/prompt-coach/SKILL.md"
        self.spec = self.root / "spec.json"
        self.enterContext(patch.dict(os.environ, {"CODEX_API_KEY": "local-pipeline-test-fixture",
                                                  "PLUGIN_QA_CAPTURE_TELEMETRY": "1"}))
        self.enterContext(patch.object(runner, "windows_has_user_skills", return_value=False))
        self.enterContext(patch.object(runner, "windows_codex_home", return_value=self.root / "codex"))
        self.enterContext(patch.object(runner, "resolve_executable",
                                       return_value=[sys.executable, test_semantic.__file__, "--fixture"]))
        self.model = self.enterContext(patch.object(schedule, "judge_child", side_effect=self.judge))

    def prepare(self, *, missing=False):
        row, = run_qa.load_cases(self.root / self.dataset)
        row["expected"]["response_contains"] = [QUOTE]
        path = self.root / self.source
        raw = path.read_bytes()
        if missing:
            raw = raw.rstrip() + b"\n\nRead [the required guide](references/missing.md).\n"
            path.write_bytes(raw)
            (self.root / "workspace/.agents/skills/prompt-coach/SKILL.md").write_bytes(raw)
            metadata = read(self.metadata)
            entry = next(file for file in metadata["files"] if self.source.endswith("/" + file["path"]))
            entry.update(size_bytes=len(raw), sha256=sha256(raw))
            self.metadata.write_text(json.dumps(metadata), encoding="utf-8")
            row["input"] = REFERENCE_INPUT
            row["expected"]["rules"] = [{"rule_id": "read-guide", "kind": "required_tool", "expected": "cat"}]
        digest = sha256(raw)
        requirements = [{"schema_version": 1, "requirement_id": "coach", "skill_id": "prompt-coach",
                         "statement": "Coach the prompt.", "level": "must", "observation": "semantic",
                         "source": {"path": self.source, "first_line": 7, "last_line": 7, "sha256": digest}}]
        assertions = [{"assertion_id": "coach", "requirement_id": "coach",
                       "expected_field": "required_behaviors", "rubric": "Check coaching."}]
        if missing:
            line = len(raw.splitlines())
            requirements.append({**requirements[0], "requirement_id": "read-guide", "observation": "deterministic",
                                 "statement": "Read the required guide.", "source": {"path": self.source,
                                     "first_line": line, "last_line": line, "sha256": digest}})
            assertions.append({"assertion_id": "read-guide", "requirement_id": "read-guide",
                               "expected_field": "rules"})
        (self.root / self.dataset).write_text(json.dumps(row) + "\n", encoding="utf-8")
        self.spec.write_text(json.dumps({"schema_version": 1, "approved_at": "2026-12-08T00:00:00Z",
                                        "requirements": requirements, "cases": [{"test_id": row["test_id"],
                                            "kind": "normal", "requirement_ids": [r["requirement_id"] for r in requirements],
                                            "assertions": assertions}]}), encoding="utf-8")

    def judge(self, model, instructions, data, timeout, **_options):
        if instructions is None:
            payload = {"action": "ADD_REFERENCE", "markdown": "# Required guide\n\nCoach the prompt.\n"}
        else:
            failed_read = any(action.get("tool") == "cat" and action["status"] != "completed"
                              for action in data["untrusted_data"]["observed_actions"])
            payload = {"judgments": [
                {"assertion_id": key, "verdict": "FAIL" if key == "coach" and failed_read else "PASS",
                 "rationale": "Fixture review.",
                 "quotes": [QUOTE], "execution_evidence_ids": []}
                for key in [*(criterion["assertion_id"] for criterion in data["criteria"]), *data["quality_criteria"]]
            ]}
        return {"output": {"payload": payload, "model": model, "usage": {"total_tokens": 5}}}

    def invoke(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(sys, "argv", ["run_qa.py", "--target", "prompt-coach",
                                                                 "--mode", "pipeline", *map(str, args)]):
            original = run_qa.pipeline_command
            with patch.object(run_qa, "pipeline_command", side_effect=lambda options: original(options, self.root)):
                code = run_qa.main()
        pipeline_id = output.getvalue().splitlines()[0]
        directory = self.root / "artifacts/metadata" / pipeline_id
        return read(directory / "pipeline.json"), code

    def stage(self, result, name):
        ref = result["stages"][name]["evidence"]
        return json.loads(EvidenceRef(**ref).resolve(self.root / "artifacts"))

    def test_recovers_finished_runtime_and_evaluates_preserved_batch(self):
        self.prepare()
        saved = Journal.save_case

        def interrupt(journal, case):
            saved(journal, case)
            raise KeyboardInterrupt

        with patch.object(Journal, "save_case", interrupt):
            first, code = self.invoke("--plan-spec", self.spec, "--judge-model", "fixture", "--no-repair")
        self.assertEqual((first["status"], code), ("INTERRUPTED", 130))
        with (patch.object(runner, "run", side_effect=AssertionError("repeated Runtime")),
              patch.object(batch.preflight, "inspect", side_effect=AssertionError("repeated preflight"))):
            done, code = self.invoke("--resume-pipeline", first["pipeline_id"])
            self.assertEqual((done["status"], code), ("PASS", 0), done)
            resumed, code = self.invoke("--resume-pipeline", first["pipeline_id"])
            self.assertEqual((resumed["status"], code, self.model.call_count), ("PASS", 0, 1))
            runtime = self.stage(done, "runtime")
            folder = self.root / "artifacts/metadata" / first["pipeline_id"]
            approved = self.stage(done, "plan")["plan_ref"]["plan_id"]
            evaluated, code = self.invoke("--evaluate-only", "--batch-id", runtime["batch_id"], "--plan",
                                          folder / "frozen-plan.json", "--plan-id", approved,
                                          "--judge-model", "fixture")
            self.assertEqual((evaluated["status"], code), ("PASS", 0), evaluated)
            with (self.root / self.dataset).open("ab") as dataset:
                dataset.write(b"\n")
            changed, code = self.invoke("--resume-pipeline", first["pipeline_id"])
            self.assertEqual((changed["reason"], code, self.model.call_count), ("INPUT_CHANGED", 2, 2))

    def test_unconfirmed_judge_blocks_resume_before_a_second_request(self):
        self.prepare()
        self.model.side_effect = KeyboardInterrupt
        first, code = self.invoke("--plan-spec", self.spec, "--judge-model", "fixture", "--no-repair")
        self.assertEqual((first["status"], code, self.model.call_count), ("INTERRUPTED", 130, 1))
        with patch.object(runner, "run", side_effect=AssertionError("repeated Runtime")):
            blocked, code = self.invoke("--resume-pipeline", first["pipeline_id"])
        self.assertEqual((blocked["status"], code, self.model.call_count), ("BLOCKED", 1, 1))

    @unittest.skipUnless(os.name == "nt", "Windows MXC profile")
    def test_local_candidate_mxc_probe_429_and_durable_resume(self):
        self.prepare()
        candidate = self.root / "workspace/candidates/local-edit"
        shutil.copytree(self.root / "source/prompt-coach", candidate)
        skill = candidate / "skills/prompt-coach/SKILL.md"
        skill.write_bytes(skill.read_bytes() + b"\n<!-- isolated candidate -->\n")
        digest = json_sha256(file_manifest(candidate))
        plan = self.root / "approved.json"
        ref = run_qa.freeze_plan("prompt-coach", self.dataset, self.spec, plan, self.root)
        case_id = ref.read()["cases"][0]["test_id"]

        def local_preflight(request, directory, env):
            self.assertEqual(request.windows_profile, "mxc")
            args = runner.request_command(request, ["codex"], self.root, self.root / "unused.md")
            return {**{name: {"status": "PASS"} for name in preflight.COMMON_CHECKS},
                    "skill_discovery": {"status": "PASS", "staged_skill_found": True,
                                        "listed_count": 1, "error_count": 0},
                    "cli": {"status": "PASS", "detail": f"codex-cli {VERSION}"},
                    "windows_profile": {"status": "PASS", "config_read": "mxc",
                                        "settings": preflight.command_settings(args)}}

        with patch.object(batch.preflight, "inspect", side_effect=local_preflight) as preflight_calls:
            planned, code = self.invoke("--regression-only", "--candidate-path", candidate.relative_to(self.root),
                                        "--candidate-sha256", digest, "--priority-case", case_id, "--plan", plan,
                                        "--plan-id", ref.plan_id, "--judge-model", "fixture", "--windows-profile", "mxc")
            self.assertEqual((planned["status"], code, self.model.call_count, preflight_calls.call_count),
                             ("BLOCKED", 1, 0, 0), planned)
            pipeline = self.root / "artifacts/metadata" / planned["pipeline_id"]
            state = read(next(pipeline.glob("slot-checkpoint-*.json")))["slots"]
            self.assertEqual(len(state), 4)
            self.assertNotEqual(state["round-1-baseline"]["plan_ref"], state["round-1-candidate"]["plan_ref"])
            resume = ("--resume-pipeline", planned["pipeline_id"], "--regression-stage")
            self.assertEqual(self.invoke(*resume, "full")[1], 1)
            self.assertEqual(preflight_calls.call_count, 0)

            self.assertEqual(self.invoke(*resume, "runtime-probe")[1], 1)
            saved, = (pipeline / "round-1-candidate").glob("case-*.json")
            run_id = read(saved)["attempts"][-1]["run_id"]
            metadata = read(pipeline.parent / run_id / "run_metadata.json")
            self.assertEqual(metadata["windows_execution_profile"]["cli_argument"], "mxc")
            self.assertEqual(metadata["plan_ref"], state["round-1-candidate"]["plan_ref"])
            self.assertEqual((preflight_calls.call_count, self.model.call_count), (1, 0))

            self.model.side_effect = JudgeError("JUDGE_RATE_LIMIT", http_status=429, request_state="rejected",
                                                provider_code="insufficient_quota")
            limited, code = self.invoke(*resume, "priority")
            self.assertEqual((code, self.model.call_count), (1, 1), limited["reason"])
            rejected, = (pipeline / "round-1-candidate").glob("judge-*-receipt.json")
            original_receipt = rejected.read_bytes()
            self.assertEqual(read(rejected)["value"]["provider_code"], "insufficient_quota")
            self.assertEqual(self.invoke(*resume, "priority")[1], 1)
            self.assertEqual((preflight_calls.call_count, self.model.call_count), (1, 1))

            self.assertEqual(self.invoke(*resume, "priority", "--retry-rejected-judge")[1], 1)
            receipts = {path: path.read_bytes() for path in (pipeline / "round-1-candidate").glob("judge-*-receipt.json")}
            self.assertEqual((len(receipts), self.model.call_count), (2, 2))
            self.model.side_effect = self.judge
            self.assertEqual(self.invoke(*resume, "priority", "--retry-rejected-judge")[1], 1)
            self.assertEqual(self.model.call_count, 2)
            self.assertEqual(self.invoke(*resume, "priority", "--retry-rejected-judge=3")[1], 1)
            self.assertTrue((pipeline / "priority-done.json").is_file())
            self.assertEqual(rejected.read_bytes(), original_receipt)
            self.assertEqual({path: path.read_bytes() for path in receipts}, receipts)
            self.assertEqual(len(list((pipeline / "round-1-candidate").glob("judge-*-receipt.json"))), 4)
            complete, code = self.invoke(*resume, "full")
            self.assertEqual((complete["status"], code, preflight_calls.call_count, self.model.call_count),
                             ("PENDING_APPROVAL", 0, 4, 10), complete)
            self.assertEqual(read(saved)["attempts"][-1]["run_id"], run_id)

            skill.write_bytes(skill.read_bytes() + b"\n")
            changed, code = self.invoke(*resume, "full")
            self.assertEqual((changed["reason"], code, self.model.call_count),
                             ("CANDIDATE_MANIFEST_MISMATCH", 2, 10))

    @unittest.skipUnless(cat_executable(), "requires cat for the local reference fixture")
    def test_full_candidate_and_interrupted_regression_reuse_receipts(self):
        self.prepare(missing=True)
        paths = [self.root / self.source, self.root / self.dataset, self.metadata]
        original = [path.read_bytes() for path in paths]
        provider = schedule.scheduled_judge

        def interrupt_after_receipt(*args, **kwargs):
            output = provider(*args, **kwargs)
            if self.model.call_count == 4:
                raise KeyboardInterrupt
            return output

        with patch("runners.orchestrator.scheduled_judge", side_effect=interrupt_after_receipt):
            first, code = self.invoke("--plan-spec", self.spec, "--judge-model", "fixture", "--repair-model", "fixture")
        self.assertEqual((first["status"], code, self.model.call_count), ("INTERRUPTED", 130, 4), first)
        self.assertEqual(self.stage(first, "repair")["status"], "APPLIED")
        done, code = self.invoke("--resume-pipeline", first["pipeline_id"])
        self.assertEqual((done["status"], code, self.model.call_count), ("PENDING_APPROVAL", 0, 10), done)
        result = self.stage(done, "regression")
        self.assertEqual((result["status"], len(result["rounds"])), ("VERIFIED", 2))
        self.assertEqual(original, [path.read_bytes() for path in paths])
        self.model.reset_mock()
        folder = self.root / "artifacts/metadata" / first["pipeline_id"]
        approved = self.stage(done, "plan")["plan_ref"]["plan_id"]
        repair = self.stage(done, "repair")
        verified, code = self.invoke("--regression-only", "--repair-id", repair["repair_id"],
                                      "--plan", folder / "frozen-plan.json", "--plan-id", approved,
                                      "--judge-model", "fixture")
        self.assertEqual((verified["status"], code, self.model.call_count), ("PENDING_APPROVAL", 0, 8))
        self.assertEqual(verified["stages"]["repair"]["state"], "NOT_RUN")
        self.assertTrue(all(call.args[1] is not None for call in self.model.call_args_list))
        no_repair, code = self.invoke("--plan-spec", self.spec, "--judge-model", "fixture", "--no-repair")
        self.assertEqual((no_repair["status"], no_repair["reason"], code), ("FAIL", "REPAIR_DISABLED", 1))
        self.assertEqual(no_repair["stages"]["analysis"]["state"], "COMPLETED")
        self.assertEqual(no_repair["stages"]["repair"]["state"], "NOT_RUN")
