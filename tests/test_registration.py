import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import run_qa
from runners import registration
from runners.integrity import file_manifest, sha256


FIXTURE = "inventory-fixture"
FIXTURE_RELEASE = "pluginrel_00000000000000000000000000000001"
COACH_RELEASE = "pluginrel_6b1218fff83081918f9139ea875987cf"
FIXTURE_ROOT = "tests/fixtures/registration"
GUIDE = "instructions/formatter/references/guide.md"


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qa-registration-")))
        (self.root / "artifacts").mkdir()
        for directory in ("config", "targets", "source", FIXTURE_ROOT):
            shutil.copytree(run_qa.ROOT / directory, self.root / directory)
        shutil.copyfile(run_qa.ROOT / "source-metadata.json", self.root / "source-metadata.json")
        self.fixture = self.root / FIXTURE_ROOT / "package"

    def read_result(self, target=FIXTURE, release=FIXTURE_RELEASE):
        path = run_qa.register_target(target, release, self.root)
        return json.loads(Path(path).read_bytes())

    def rejected(self, pattern, release=FIXTURE_RELEASE):
        with self.assertRaisesRegex(ValueError, pattern):
            run_qa.register_target(FIXTURE, release, self.root)
        records = sorted((self.root / "artifacts/metadata").glob("registration-*/registration.json"))
        self.assertEqual(len(records), 1)
        result = json.loads(records[0].read_bytes())
        self.assertEqual(result["status"], "REJECTED")
        self.assertRegex(result["error"], pattern)
        self.assertNotIn("inventory", result)
        return result["checks"]

    def replace_metadata(self, field, paths):
        path = self.fixture.parent / "source-metadata.json"
        metadata = json.loads(path.read_bytes())
        metadata["verification"][field] = paths
        path.write_text(json.dumps(metadata), encoding="utf-8")

    def test_both_targets_share_registration_and_preserve_original_hashes(self):
        for target, release, skills in (
            ("prompt-coach", COACH_RELEASE, ["prompt-coach"]),
            (FIXTURE, FIXTURE_RELEASE, ["checker", "formatter"]),
        ):
            with self.subTest(target=target):
                spec = run_qa.load_target(target, self.root)
                package = self.root / spec["original_source"]
                metadata = self.root / spec["source_metadata"]
                before = file_manifest(package), sha256(metadata.read_bytes())
                record = self.read_result(target, release)
                self.assertEqual(record["status"], "REGISTERED")
                inventory = record["inventory"]
                self.assertEqual(inventory["release_id"], release)
                self.assertEqual([skill["skill_id"] for skill in inventory["skills"]], skills)
                self.assertEqual(before, (file_manifest(package), sha256(metadata.read_bytes())))
                checks = record["checks"]
                self.assertEqual(checks["before"], checks["after"])
                self.assertEqual(checks["after"]["source"]["status"], "PASS")
                self.assertEqual(checks["after"]["metadata"]["status"], "PASS")

    def test_fixture_lists_each_skill_and_declared_reference_hash(self):
        inventory = self.read_result()["inventory"]
        checker, formatter = inventory["skills"]
        expected = {"path": GUIDE, "size_bytes": len((self.fixture / GUIDE).read_bytes()),
                    "sha256": sha256((self.fixture / GUIDE).read_bytes())}
        self.assertEqual(inventory["references"], [expected])
        self.assertEqual(formatter["references"], [expected])
        self.assertEqual(checker["references"], [])

    def test_rejects_invalid_release_syntax(self):
        self.rejected("INVALID_RELEASE_ID", "invalid-release")

    def test_rejects_valid_format_but_wrong_release(self):
        self.rejected("INVALID_RELEASE_ID", COACH_RELEASE)

    def test_rejects_package_relative_path_escape(self):
        self.replace_metadata("declared_reference_documents", ["../source-metadata.json"])
        checks = self.rejected("Invalid package-relative")
        self.assertEqual(checks["before"], checks["after"])

    def test_rejects_package_root_escape(self):
        (self.root / "targets/inventory-fixture.yaml").write_text(
            "target_id: inventory-fixture\noriginal_source: ../outside\n", encoding="utf-8",
        )
        self.rejected("Invalid package-relative")

    def test_rejects_link_inside_package(self):
        outside = self.root / "outside"
        outside.mkdir()
        link = self.fixture / "linked"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        else:
            link.symlink_to(outside, target_is_directory=True)
        checks = self.rejected("SNAPSHOT_INVALID: Unexpected link or reparse point")
        self.assertEqual(checks["before"]["source"]["status"], "FAIL")

    def test_rejects_link_in_package_root_ancestors(self):
        link = self.root / "linked"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.fixture.parent), str(link))
        else:
            link.symlink_to(self.fixture.parent, target_is_directory=True)
        config = self.root / "targets/inventory-fixture.yaml"
        config.write_text(config.read_text().replace(FIXTURE_ROOT + "/package", "linked/package"), encoding="utf-8")
        self.rejected("without links or reparse points")

    def test_rejects_hard_link(self):
        item = self.fixture / GUIDE
        outside = self.root / "outside.md"
        shutil.copyfile(item, outside)
        item.unlink()
        os.link(outside, item)
        self.rejected("SNAPSHOT_INVALID: Unexpected hard link")

    def test_rejects_broken_reference_with_valid_snapshot_files(self):
        self.replace_metadata("declared_reference_documents", ["instructions/formatter/missing.md"])
        self.rejected("BROKEN_REFERENCE")

    def test_rejects_same_size_tampered_file(self):
        path = self.fixture / GUIDE
        path.write_bytes(path.read_bytes().replace(b"single", b"double"))
        checks = self.rejected("SNAPSHOT_INVALID")
        self.assertEqual(checks["before"]["source"]["differences"]["changed"], [GUIDE])

    def test_rejects_change_during_inventory_and_records_the_after_hash(self):
        scan = registration.inventory_files

        def scan_and_change(*args):
            result = scan(*args)
            (self.fixture / GUIDE).write_bytes(b"Changed during registration\n")
            return result

        with patch.object(registration, "inventory_files", side_effect=scan_and_change):
            checks = self.rejected("SOURCE_CHANGED")
        self.assertEqual(checks["before"]["source"]["status"], "PASS")
        self.assertEqual(checks["after"]["source"]["differences"]["changed"], [GUIDE])
