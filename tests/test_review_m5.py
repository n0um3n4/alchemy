"""Temporary evidence inventories and synthetic build identities for M5 review."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    from scripts import review_m5 as review


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "reports" / "ack.json"
        self.file.parent.mkdir()
        self.file.write_bytes(b'{"status":"verified"}')
        self.digest = review.checksum(self.file)
        self.line = f"{self.digest}  reports/ack.json\n"

    def pin(self, text):
        path = self.root / "SHA256SUMS"
        path.write_text(text)
        return review.checksum(path)

    def test_references_must_match_the_inventory(self):
        inventory = review.Inventory(self.root, self.pin(self.line))
        ref = {"path": "reports/ack.json", "sha256": self.digest}
        self.assertEqual(inventory.load(inventory.reference(ref))["status"], "verified")
        for change in ({"path": "../ack.json"}, {"sha256": "0" * 64}, {"path": "other.json"}):
            with self.assertRaises(ValueError):
                inventory.reference(ref | change)

    def test_changed_or_reindexed_copy_rejected(self):
        pin = self.pin(self.line)
        self.file.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            review.Inventory(self.root, pin)
        self.pin(f"{review.checksum(self.file)}  reports/ack.json\n")
        with self.assertRaises(ValueError):
            review.Inventory(self.root, pin)

    def test_links_extra_files_duplicate_entries_and_parent_traversal(self):
        for lines in (self.line * 2, f"{self.digest}  ../reports/ack.json\n"):
            with self.assertRaises(ValueError):
                review.Inventory(self.root, self.pin(lines))
        pin = self.pin(self.line)
        (self.root / "extra").touch()
        with self.assertRaises(ValueError):
            review.Inventory(self.root, pin)
        (self.root / "extra").unlink()
        self.file.parent.rename(self.root / "raw")
        self.file.parent.symlink_to(self.root / "raw")
        with self.assertRaises(ValueError):
            review.Inventory(self.root, pin)

    def test_ambiguous_metadata_rejected(self):
        self.file.write_bytes(b'{"status":"blocked","status":"verified"}')
        inventory = review.Inventory(self.root, self.pin(f"{review.checksum(self.file)}  reports/ack.json\n"))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            inventory.load("reports/ack.json")

    def test_missing_and_repeated_evidence_rejected(self):
        inventory = review.Inventory(self.root, self.pin(self.line))
        ref = {"path": "reports/ack.json", "sha256": self.digest}
        for evidence in ([], [ref, ref]):
            with self.assertRaises(ValueError):
                inventory.evidence({"evidence": evidence})
        self.file.unlink()
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            review.Inventory(self.root, inventory.pin)

    def test_workflow_and_source_are_checked_before_reading_subject(self):
        attestation = self.file.with_name("attestation.jsonl")
        attestation.write_bytes(b"synthetic")
        digest = review.checksum(attestation)
        inventory = review.Inventory(self.root, self.pin(self.line + f"{digest}  reports/attestation.jsonl\n"))
        name = "reports/ack.json"
        record = {"manifest": {"path": name, "sha256": self.digest},
                  "attestation": {"path": "reports/attestation.jsonl", "sha256": digest}}
        trust = Path("separate-root")
        with patch.object(review, "verify_subject", return_value={"passed": False}) as verify:
            with self.assertRaisesRegex(ValueError, "attestation"):
                review.signed_subject(inventory, trust, record, name, "a" * 64, review.PACKAGE_WORKFLOW)
            verify.assert_called_once_with(self.file, attestation, trust, review.PACKAGE_WORKFLOW, "a" * 64, 0)

    def test_rollback_needs_three_distinct_builds(self):
        for builds in ({"candidate": "c", "previous": "p"},
                       {"candidate": "c", "previous": "p", "earlier": "p"}):
            suite = {"package_sets": {role: {"commit": build * 64} for role, build in builds.items()}}
            with self.assertRaisesRegex(ValueError, "distinct"):
                review.package_sets(None, suite, None)
