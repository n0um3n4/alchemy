"""Use temporary qualification archives and a stand-in for offline gh verification."""
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    import package_candidates as packages
    import stage_distribution as stage


class DistributionTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.output = root / "copy"
        self.inputs = root / "packages"
        self.inputs.mkdir()
        trust = root / "root.jsonl"
        trust.write_text("synthetic root")
        (self.inputs / "attestation.jsonl").write_text("synthetic bundle")
        (self.inputs / "scratch").write_text("must stay local")
        revision = packages.checked_output("git", "rev-parse", "HEAD")
        manifest = {"schema_version": 1, "stage": "qualification", "source_commit": revision,
                    "platform": packages.PLATFORM, "packages": {}}
        for product, files in packages.PRODUCT_FILES.items():
            payload = {name: b"fixture" for name in [*files, "LICENSE", "INSTALL.md", "bom.cdx.json"]}
            payload["BUILD.json"] = packages.encoded({"product": product, "source_commit": revision,
                                                     "platform": packages.PLATFORM})
            path = self.inputs / packages.archive_name(product, revision)
            packages.write_archive(path, payload)
            manifest["packages"][product] = {
                "file": path.name, "sha256": packages.checksum(path), "bytes": path.stat().st_size,
                "members": {name: {"bytes": len(raw), "sha256": sha256(raw).hexdigest(),
                                   "mode": packages.member_mode(name)} for name, raw in payload.items()}}
        path = self.inputs / packages.MANIFEST
        path.write_bytes(packages.encoded(manifest))
        self.identity = stage.Identity(revision, packages.checksum(path), trust)
        self.signature = self.enterContext(patch.object(stage, "verify_subject", return_value={"passed": True}))

    def assemble(self):
        return stage.assemble(self.inputs, self.output, self.identity)

    def test_exact_files_are_reproducible(self):
        expected = self.assemble()
        stage.verify_copy(self.output, self.identity, expected)
        self.assertEqual(self.signature.call_count, 2)
        self.assertFalse((self.output / "scratch").exists())
        self.assertEqual(len(list(self.output.iterdir())), 20)
        with self.assertRaises(ValueError):
            self.assemble()
        self.output = self.output.with_name("again")
        self.assertEqual(self.assemble(), expected)

    def test_bad_signature_or_pin_leaves_no_partial_copy(self):
        self.signature.return_value = {"passed": False}
        with self.assertRaisesRegex(ValueError, "attestation"):
            self.assemble()
        self.assertFalse(self.output.exists())
        self.signature.reset_mock()
        (self.inputs / packages.MANIFEST).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "manifest digest"):
            self.assemble()
        self.signature.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_external_inventory_detects_replacement(self):
        original = self.assemble()
        (self.output / "REVIEW.md").write_bytes(b"replacement")
        with self.assertRaisesRegex(ValueError, "inventory"):
            stage.verify_copy(self.output, self.identity, original)
        (self.output / "SHA256SUMS").write_bytes(stage.inventory(self.output, self.identity))
        with self.assertRaisesRegex(ValueError, "inventory"):
            stage.verify_copy(self.output, self.identity, original)

    def test_member_copies_remain_bound_even_with_new_inventory(self):
        self.assemble()
        (self.output / "entropy-bom.cdx.json").write_bytes(b"wrong")
        sums = self.output / "SHA256SUMS"
        sums.write_bytes(stage.inventory(self.output, self.identity))
        with self.assertRaisesRegex(ValueError, "member"):
            stage.verify_copy(self.output, self.identity, packages.checksum(sums))

    def test_external_trust_and_regular_files_only(self):
        digest = self.assemble()
        identity = stage.Identity(self.identity.source, self.identity.manifest, self.output / "REVIEW.md")
        with self.assertRaisesRegex(ValueError, "trust"):
            stage.verify_copy(self.output, identity, digest)
        extra = self.output / "extra"
        extra.mkdir()
        with self.assertRaisesRegex(ValueError, "file set"):
            stage.verify_copy(self.output, self.identity, digest)
        extra.rmdir()
        notes = self.output / "REVIEW.md"
        notes.unlink()
        notes.symlink_to(stage.NOTES)
        with self.assertRaisesRegex(ValueError, "regular"):
            stage.verify_copy(self.output, self.identity, digest)
