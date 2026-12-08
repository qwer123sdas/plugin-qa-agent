import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import run_qa
from runners.contracts import ContractError
from runners.drafting import generate_draft
from runners.integrity import json_sha256, sha256
from runners.registration import register_package


ROOT = run_qa.ROOT
TARGET = "inventory-fixture"
SKILL = "formatter"
FIXTURES = "tests/fixtures/drafting"
RESPONSE = ROOT / FIXTURES / "formatter-response.json"
REGRESSION = FIXTURES + "/regression.jsonl"


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qa-draft-")))
        self.raw = RESPONSE.read_bytes()
        self.candidate = json.loads(self.raw)

    def generate(self, adapter, directory=None):
        return generate_draft(
            ROOT, directory or self.directory, TARGET, SKILL, REGRESSION,
            lambda: register_package(ROOT, TARGET, run_qa.load_target(TARGET, ROOT)),
            adapter, run_qa.case_rows, run_qa.validate_case,
        )

    def read_receipt(self, directory=None):
        return json.loads(((directory or self.directory) / "generation.json").read_bytes())

    def assert_not_runnable(self, receipt):
        output = self.directory / "frozen.json"
        with patch.object(run_qa, "run_batch") as batch:
            for args in (["--plan-spec", str(receipt), "--freeze-plan", str(output)],
                         ["--plan", str(receipt), "--plan-id", "plan-unapproved"]):
                with patch.object(sys, "argv", ["run_qa.py", "--target", "prompt-coach", "--mode", "smoke", *args]):
                    with self.assertRaises(SystemExit) as stopped:
                        run_qa.main()
                    self.assertEqual(stopped.exception.code, 2)
            batch.assert_not_called()
        self.assertFalse(output.exists())

    def test_draft_links_verified_sources_and_legacy_hashes_without_exporting_a_plan(self):
        regression_raw = (ROOT / REGRESSION).read_bytes()

        def fixture(request):
            documents = request["untrusted_source_excerpts"]
            self.assertEqual([Path(item["path"]).name for item in documents], ["SKILL.md", "guide.md"])
            self.assertEqual(documents[1]["lines"][2], "Use a single line.")
            self.assertEqual(request["regressions"][0]["test_id"], "FMT-LEGACY-1")
            self.assertNotIn("input", request["regressions"][0])
            return self.raw

        path = Path(self.generate(fixture))
        record = self.read_receipt()
        self.assertEqual(record["status"], "DRAFT")
        self.assertEqual(record["model_calls"], 0)
        draft = record["draft"]
        self.assertEqual(draft["required_coverage_gaps"], ["FMT-FOLLOW-GUIDE"])
        self.assertIn("FMT-FOLLOW-GUIDE", draft["ambiguities"])
        self.assertEqual([case["binding"]["kind"] for case in draft["cases"]],
                         ["normal", "exception", "boundary", "regression"])
        for case in draft["cases"]:
            self.assertEqual(case["binding"]["requirement_ids"], ["FMT-SINGLE-LINE"])
            self.assertEqual(len(case["source_requirement_references"]), 1)
        ref = draft["cases"][3]["regression"]
        self.assertEqual(ref["dataset_sha256"], sha256(regression_raw))
        self.assertEqual(ref["expected_sha256"], json_sha256(json.loads(regression_raw)["expected"]))
        self.assertNotIn("case", draft["cases"][3])
        self.assertEqual((ROOT / REGRESSION).read_bytes(), regression_raw)
        self.assert_not_runnable(path)

    def test_schema_and_reference_errors_preserve_only_rejection_evidence(self):
        def cases():
            yield b'{"schema_version":1,', "INVALID_JSON"
            for field, value, code in (
                ("requirement_ids", ["MISSING"], "UNKNOWN_REQUIREMENT"),
                ("assertions", [], "INVALID_FIELDS"),
                ("kind", "undefined", "INVALID_FIELDS"),
            ):
                candidate = copy.deepcopy(self.candidate)
                candidate["cases"][0][field] = value
                yield json.dumps(candidate).encode(), code
            for key, value, code in (
                ("path", "tests/fixtures/registration/package/instructions/checker/SKILL.md", "BROKEN_REFERENCE"),
                ("last_line", 999, "BROKEN_REFERENCE"),
                ("sha256", "0" * 64, "SOURCE_CHANGED"),
            ):
                candidate = copy.deepcopy(self.candidate)
                candidate["requirements"][0]["source"][key] = value
                yield json.dumps(candidate).encode(), code
            candidate = copy.deepcopy(self.candidate)
            candidate["cases"][3]["case"] = candidate["cases"][0]["case"]
            yield json.dumps(candidate).encode(), "BROKEN_REFERENCE"
            candidate = copy.deepcopy(self.candidate)
            candidate["cases"][0]["assertions"][0]["expected_field"] = "missing"
            yield json.dumps(candidate).encode(), "BROKEN_REFERENCE"
            candidate = copy.deepcopy(self.candidate)
            candidate["cases"][0]["assertions"][0].pop("rubric")
            yield json.dumps(candidate).encode(), "INVALID_ASSERTION"
            candidate = copy.deepcopy(self.candidate)
            candidate["cases"].pop(2)
            yield json.dumps(candidate).encode(), "MISSING_CASE_KIND"
            candidate = copy.deepcopy(self.candidate)
            candidate["cases"][0]["case"]["input"] = "sk-local_fixture_credential"
            yield json.dumps(candidate).encode(), "SECRET_IN_GENERATOR_OUTPUT"

        for index, (raw, code) in enumerate(cases()):
            with self.subTest(code=code, index=index):
                directory = self.directory / str(index)
                directory.mkdir()
                with self.assertRaisesRegex(ContractError, code):
                    self.generate(lambda _: raw, directory)
                receipt = self.read_receipt(directory)
                self.assertEqual((receipt["status"], receipt["error_code"]), ("REJECTED", code))
                self.assertNotIn("draft", receipt)
        self.assert_not_runnable(self.directory / "0/generation.json")

    def test_generator_failure_and_interruption_record_terminal_status(self):
        for error, status in ((KeyboardInterrupt, "INTERRUPTED"), (RuntimeError, "REJECTED")):
            with self.subTest(status=status):
                directory = self.directory / status
                directory.mkdir()
                with self.assertRaises(KeyboardInterrupt if error is KeyboardInterrupt else ContractError):
                    self.generate(Mock(side_effect=error), directory)
                receipt = self.read_receipt(directory)
                self.assertEqual((receipt["status"], receipt["stage"]), (status, "adapter"))
                self.assertNotIn("draft", receipt)
                self.assert_not_runnable(directory / "generation.json")

    def test_process_killed_during_generation_leaves_start_marker_only(self):
        script = """
from pathlib import Path
import sys
import time
from test_drafting import DraftTests

def block(_):
    Path(sys.argv[1], "adapter-entered").touch()
    time.sleep(30)

DraftTests().generate(block, Path(sys.argv[1]))
"""
        script = "import sys; sys.path.insert(0, 'tests')\n" + script
        with subprocess.Popen([sys.executable, "-B", "-c", script, str(self.directory)], cwd=ROOT) as process:
            try:
                deadline = time.monotonic() + 10
                while not (self.directory / "adapter-entered").exists():
                    self.assertIsNone(process.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
        self.assertNotEqual(process.returncode, 0)
        marker = self.directory / "generation-start.json"
        self.assertEqual(json.loads(marker.read_bytes())["status"], "STARTED")
        self.assertFalse((self.directory / "generation.json").exists())
        self.assert_not_runnable(marker)

    def test_approved_spec_with_required_coverage_gap_cannot_freeze(self):
        source = "source/prompt-coach/skills/prompt-coach/SKILL.md"
        requirement = {
            "schema_version": 1, "requirement_id": "COVERED", "skill_id": "prompt-coach",
            "statement": "Coach the prompt.", "level": "must", "observation": "semantic",
            "source": {"path": source, "first_line": 7, "last_line": 7, "sha256": sha256((ROOT / source).read_bytes())},
        }
        spec = {
            "schema_version": 1, "approved_at": "2026-12-08T00:00:00Z",
            "requirements": [requirement, {**requirement, "requirement_id": "GAP"}],
            "cases": [{"test_id": "PC-SMOKE-001", "kind": "normal", "requirement_ids": ["COVERED"],
                       "assertions": [{"assertion_id": "COACH", "requirement_id": "COVERED",
                                       "expected_field": "required_behaviors"}]}],
        }
        spec_path, output = self.directory / "spec.json", self.directory / "plan.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "REQUIRED_COVERAGE_GAP.*GAP"):
            run_qa.freeze_plan("prompt-coach", None, spec_path, output)
        self.assertFalse(output.exists())
