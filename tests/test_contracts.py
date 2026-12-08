from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import run_qa
from runners import batch, codex_runner as runner, historical
from runners.contracts import ContractError, plan_bytes
from runners.integrity import UNKNOWN, json_sha256, sha256


TARGET = "prompt-coach"
SMOKE = "datasets/prompt-coach/smoke.jsonl"
RUNTIME = "datasets/prompt-coach/step5-runtime.jsonl"
SOURCE = "source/prompt-coach/skills/prompt-coach/SKILL.md"
ARTIFACTS = run_qa.ROOT / "artifacts"
POC = "8d3e35d9fb944a81b5e7bf523fd33d15"
TIMEOUT = "e002979794b241f29c4be1a493222acd"
NO_APPS = "cfcca2e5278d4379b95eb2c34b850bdd"
STEP5_BATCH = "batch-82726f423d204e89948f0d55231412d6"


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qa-contracts-")))
        for path in ("targets", "config", "source", "datasets", "workspace"):
            shutil.copytree(run_qa.ROOT / path, self.root / path)
        shutil.copyfile(run_qa.ROOT / "source-metadata.json", self.root / "source-metadata.json")
        self.spec_path = self.root / "spec.json"
        self.plan_path = self.root / "frozen.json"

    def spec(self, dataset):
        requirement = {
            "schema_version": 1, "requirement_id": "REQ-COACH", "skill_id": TARGET,
            "statement": "Treat every user input as a prompt to coach.",
            "level": "must", "observation": "semantic",
            "source": {"path": SOURCE, "first_line": 7, "last_line": 7,
                       "sha256": sha256((self.root / SOURCE).read_bytes())},
        }
        cases = []
        for case in run_qa.load_cases(self.root / dataset):
            cases.append({
                "test_id": case["test_id"], "requirement_ids": ["REQ-COACH"], "kind": "regression",
                "assertions": [{"assertion_id": case["test_id"] + "-COACH", "requirement_id": "REQ-COACH",
                                "expected_field": "required_behaviors", "rubric": "Preserves the coaching intent"}],
            })
        return {"schema_version": 1, "approved_at": "2026-12-08T00:00:00Z",
                "requirements": [requirement], "cases": cases}

    def freeze(self, dataset=SMOKE, spec=None, output=None):
        self.spec_path.write_text(json.dumps(self.spec(dataset) if spec is None else spec), encoding="utf-8")
        return run_qa.freeze_plan(TARGET, dataset, self.spec_path, output or self.plan_path, self.root)

    def test_legacy_and_frozen_datasets_preserve_bytes_and_expectations(self):
        for dataset, count in ((SMOKE, 1), (RUNTIME, 3)):
            with self.subTest(dataset=dataset):
                path = self.root / dataset
                raw = path.read_bytes()
                original = run_qa.load_cases(path)
                legacy = run_qa.prepare_cases(TARGET, self.root, dataset)
                output = self.root / f"{path.stem}.json"
                ref = self.freeze(dataset, output=output)
                prepared = run_qa.prepare_plan(TARGET, output, ref.plan_id, self.root)
                self.assertEqual(len(prepared), count)
                self.assertEqual([replace(request, plan_ref=None) for request in prepared], legacy)
                for request, row, frozen in zip(prepared, original, ref.read()["cases"], strict=True):
                    self.assertEqual(request.prepared_inputs.expected_sha256, json_sha256(row["expected"]))
                    self.assertEqual(frozen["expected_sha256"], request.prepared_inputs.expected_sha256)
                    self.assertEqual(request.prepared_inputs.dataset_sha256, sha256(raw))
                self.assertEqual(path.read_bytes(), raw)

    def test_duplicate_requirement_assertion_and_case_ids_are_rejected(self):
        for kind in ("requirements", "assertions", "cases"):
            spec = self.spec(SMOKE)
            entries = spec["cases"][0]["assertions"] if kind == "assertions" else spec[kind]
            entries.append(entries[0])
            with self.subTest(kind=kind), self.assertRaisesRegex(ContractError, "DUPLICATE_ID"):
                self.freeze(spec=spec)
            self.assertFalse(self.plan_path.exists())
        dataset = self.root / SMOKE
        dataset.write_bytes(dataset.read_bytes() * 2)
        with self.assertRaisesRegex(ContractError, "DUPLICATE_ID.*line 2"):
            run_qa.prepare_cases(TARGET, self.root)

    def test_unregistered_requirement_and_broken_references_are_rejected(self):
        spec = self.spec(SMOKE)
        spec["cases"][0]["requirement_ids"] = ["UNKNOWN-REQ"]
        with self.assertRaisesRegex(ContractError, "UNKNOWN_REQUIREMENT"):
            self.freeze(spec=spec)
        spec = self.spec(SMOKE)
        spec["requirements"][0]["source"]["last_line"] = 999
        with self.assertRaisesRegex(ContractError, "BROKEN_REFERENCE"):
            self.freeze(spec=spec)
        spec = self.spec(SMOKE)
        spec["requirements"][0]["source"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ContractError, "SOURCE_CHANGED"):
            self.freeze(spec=spec)
        spec = self.spec(SMOKE)
        spec["cases"][0]["assertions"][0]["expected_field"] = "absent"
        with self.assertRaisesRegex(ContractError, "BROKEN_REFERENCE"):
            self.freeze(spec=spec)
        path = self.root / SMOKE
        row = run_qa.load_cases(path)[0]
        row["expected"]["source_requirement_references"] = [SOURCE + ":99"]
        path.write_text(json.dumps(row), encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "BROKEN_REFERENCE"):
            run_qa.prepare_cases(TARGET, self.root)

    def test_changed_expectations_are_rejected_by_approval_and_batch_gate(self):
        ref = self.freeze()
        requests = run_qa.prepare_plan(TARGET, self.plan_path, ref.plan_id, self.root)
        with patch.object(batch.preflight, "inspect") as preflight:
            altered = replace(requests[0], response_contains=("Changed",))
            with self.assertRaisesRegex(ContractError, "EXPECTATIONS_CHANGED"):
                batch.run_batch([altered])
            preflight.assert_not_called()
        path = self.root / SMOKE
        row = run_qa.load_cases(path)[0]
        row["expected"]["expected_language"] = "Changed"
        path.write_text(json.dumps(row), encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "EXPECTATIONS_CHANGED"):
            run_qa.prepare_plan(TARGET, self.plan_path, ref.plan_id, self.root)
        with self.assertRaisesRegex(ContractError, "DATASET_CHANGED"):
            batch.run_batch(requests)

    def test_rubric_changes_cannot_reuse_approval_or_overwrite_a_plan(self):
        ref = self.freeze()
        with self.assertRaises(FileExistsError):
            self.freeze()
        plan = ref.read()
        plan["spec"]["cases"][0]["assertions"][0]["rubric"] = "Changed"
        self.plan_path.write_bytes(plan_bytes(plan))
        with self.assertRaisesRegex(ContractError, "PLAN_CHANGED"):
            run_qa.prepare_plan(TARGET, self.plan_path, ref.plan_id, self.root)

    def test_noncanonical_plan_bytes_are_rejected_across_processes(self):
        ref = self.freeze()
        self.plan_path.write_bytes(self.plan_path.read_bytes() + b"\n")
        with self.assertRaisesRegex(ContractError, "PLAN_CHANGED"):
            run_qa.prepare_plan(TARGET, self.plan_path, ref.plan_id, self.root)

    def test_runtime_rechecks_plan_after_staging_and_preserves_rejection(self):
        ref = self.freeze()
        request, = run_qa.prepare_plan(TARGET, self.plan_path, ref.plan_id, self.root)
        checkpoint = runner.RunIntegrity.before_launch

        def change_after_checkpoint(integrity, workspace):
            persisted = checkpoint(integrity, workspace)
            self.plan_path.write_bytes(self.plan_path.read_bytes() + b" ")
            return persisted

        probe = subprocess.CompletedProcess([], 0, f"codex-cli {request.verified_version}\n".encode(), b"")
        with (patch.dict(os.environ, {"CODEX_API_KEY": "offline-fixture-placeholder",
                                      "PLUGIN_QA_CAPTURE_TELEMETRY": "0"}),
              patch.object(runner, "resolve_executable", return_value=["offline-fixture"]),
              patch.object(runner.subprocess, "run", return_value=probe),
              patch.object(runner, "windows_has_user_skills", return_value=False),
              patch.object(runner, "windows_codex_home", return_value=self.root),
              patch.object(runner.RunIntegrity, "before_launch", change_after_checkpoint),
              patch.object(runner, "launch") as launch):
            result = runner.run(request)
        launch.assert_not_called()
        record = json.loads(result.metadata_path.read_bytes())
        self.assertEqual(result.status, "integrity_failed")
        self.assertEqual(result.verdict, "ERROR")
        self.assertFalse(record["launch_attempted"])
        self.assertEqual(record["plan_ref"], ref.record())
        self.assertEqual(record["plan_check"], {"status": "FAIL", "code": "PLAN_CHANGED"})
        terminal = result.metadata_path.with_name("integrity-end.json")
        self.assertEqual(json.loads(terminal.read_bytes())["plan_check"], record["plan_check"])
        self.assertEqual(record["integrity"]["execution_integrity"], "FAIL")

    def test_approved_plan_reaches_real_local_subprocess(self):
        ref = self.freeze()
        request, = run_qa.prepare_plan(TARGET, self.plan_path, ref.plan_id, self.root)
        fixture = self.root / "local_runner.py"
        fixture.write_text(
            "import json, pathlib, sys\n"
            "if sys.argv[1] == '--version':\n"
            f"    print('codex-cli {request.verified_version}')\n"
            "else:\n"
            "    sys.stdin.buffer.read()\n"
            "    pathlib.Path(sys.argv[1]).write_text('local response', encoding='utf-8')\n"
            "    print(json.dumps({'type': 'item.completed', 'item': "
            "{'type': 'agent_message', 'text': 'local response'}}))\n"
            "    print(json.dumps({'type': 'turn.completed'}))\n",
            encoding="utf-8",
        )
        with (patch.dict(os.environ, {"CODEX_API_KEY": "offline-fixture-placeholder",
                                      "PLUGIN_QA_CAPTURE_TELEMETRY": "0"}),
              patch.object(runner, "resolve_executable", return_value=[sys.executable, str(fixture)]),
              patch.object(runner, "windows_has_user_skills", return_value=False),
              patch.object(runner, "windows_codex_home", return_value=self.root),
              patch.object(runner, "build_command", side_effect=lambda cli, _, answer, __: [*cli, str(answer), "-"])):
            result = runner.run(request)
        record = json.loads(result.metadata_path.read_bytes())
        self.assertTrue(record["launch_attempted"])
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(record["plan_check"], {"status": "PASS"})
        self.assertEqual(record["qa_evaluation"]["checks"]["final_response"], "PASS")
        self.assertEqual(record["qa_evaluation"]["checks"]["skill_injection"], UNKNOWN)

    def test_evidence_reference_detects_changes_and_invalid_ranges(self):
        path = self.root / "trace.jsonl"
        path.write_bytes(b"first\nsecond\n")
        ref, data = historical.EvidenceRef.capture(self.root, "RUN", "trace", path.name, partial=True)
        self.assertEqual(ref.resolve(self.root), data)
        self.assertEqual(replace(ref, byte_range=(6, 12)).resolve(self.root), b"second")
        with self.assertRaisesRegex(ContractError, "BROKEN_REFERENCE"):
            replace(ref, byte_range=(6, 50)).resolve(self.root)
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ContractError, "EVIDENCE_CHANGED"):
            ref.resolve(self.root)

    def test_archived_completion_without_saved_response_remains_unobservable(self):
        metadata = self.root / "metadata" / "RUN"
        traces = self.root / "traces" / "RUN"
        metadata.mkdir(parents=True)
        traces.mkdir(parents=True)
        (metadata / "run_metadata.json").write_text(json.dumps({
            "run_id": "RUN", "execution_status": "exited_zero", "exit_code": 0,
        }), encoding="utf-8")
        (traces / "trace.jsonl").write_text('{"type":"turn.completed"}\n', encoding="utf-8")
        replay = historical.replay_run(self.root, "RUN", TARGET)
        self.assertEqual(replay["axes"]["cli_execution"], "PASS")
        self.assertEqual(replay["axes"]["final_response"], UNKNOWN)
        self.assertEqual(replay["replay_verdict"], "INCONCLUSIVE")


@unittest.skipUnless((ARTIFACTS / "traces" / POC / "trace.jsonl").is_file(), "Local STEP 4 evidence not present")
class HistoricalContractTests(unittest.TestCase):
    def test_completed_cli_injection_response_shell_error_and_legacy_integrity(self):
        observed = historical.replay_run(ARTIFACTS, POC, TARGET)
        axes = observed["axes"]
        for axis in ("cli_execution", "skill_injection", "final_response"):
            self.assertEqual(axes[axis], "PASS")
        self.assertEqual(axes["optional_tools"], {"powershell": "FAIL"})
        self.assertEqual(observed["command_executions"][0]["host_error"], "0x8009001D")
        self.assertEqual(axes["environment"], "DEGRADED")
        self.assertEqual(observed["replay_verdict"], "INCONCLUSIVE")
        for axis in ("original_integrity", "execution_integrity", "evidence_completeness", "semantic_expectations"):
            self.assertEqual(axes[axis], UNKNOWN)
        self.assertEqual(observed["plan_ref"], UNKNOWN)
        self.assertEqual(observed["token_usage"], UNKNOWN)
        required = historical.replay_run(ARTIFACTS, POC, TARGET, required_tools=("powershell",))
        self.assertEqual(required["axes"]["required_tools"], {"powershell": "BLOCKED"})

    def test_timeout_with_explicit_injection_and_apps_disabled_pair(self):
        timeout = historical.replay_run(ARTIFACTS, TIMEOUT, TARGET)
        self.assertEqual(timeout["execution_status"], "timeout")
        self.assertEqual(timeout["axes"]["skill_injection"], "PASS")
        self.assertEqual(timeout["axes"]["final_response"], UNKNOWN)
        self.assertEqual(timeout["evidence"]["trace"]["collection_status"], "partial")
        self.assertEqual(timeout["evidence"]["response"]["collection_status"], "missing")
        self.assertEqual(timeout["replay_verdict"], "BLOCKED")
        for variant, injection, discovery in (("A", UNKNOWN, "FAIL"), ("B", "PASS", "PASS")):
            with self.subTest(variant=variant):
                replay = historical.replay_run(ARTIFACTS, NO_APPS, TARGET, ab_variant=variant)
                self.assertTrue(replay["apps_disabled"])
                self.assertEqual(replay["execution_status"], "timeout")
                self.assertEqual(replay["axes"]["skill_injection"], injection)
                self.assertEqual(replay["axes"]["skill_discovery"], discovery)
                self.assertEqual(replay["axes"]["final_response"], UNKNOWN)
                self.assertEqual(replay["evidence"]["response"]["size_bytes"], 0)
                self.assertEqual(replay["replay_verdict"], "BLOCKED")

    def test_preserved_step5_batch_can_be_read(self):
        record = json.loads((ARTIFACTS / "metadata" / STEP5_BATCH / "batch.json").read_bytes())
        batch_record = historical.read_batch_record(record)
        self.assertEqual(batch_record["plan_ref"], UNKNOWN)
        self.assertEqual(batch_record["cost"], UNKNOWN)
        self.assertEqual([case["test_id"] for case in batch_record["cases"]],
                         ["PC-RUNTIME-001", "PC-RUNTIME-002", "PC-RUNTIME-003"])
        self.assertTrue(all(case["verdict"] == "BLOCKED" for case in batch_record["cases"]))
