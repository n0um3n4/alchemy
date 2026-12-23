"""Exercise the inputs to offline M5 provenance verification."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    from scripts import check_candidate_provenance as provenance


class VerificationMaterialTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.trust = self.root / "independent.jsonl"
        self.trust.touch()
        self.candidate = self.root / "packages" / "candidate-manifest.json"
        self.integration = self.root / "integration" / "m4-manifest.json"
        for subject in (self.candidate, self.integration):
            subject.parent.mkdir()
            subject.with_name("attestation.jsonl").touch()

    def offline(self, trust):
        with patch.object(provenance.subprocess, "run", side_effect=AssertionError("Unexpected download")):
            return provenance.verification_material(self.candidate, self.integration, self.root, trust)

    def test_offline_uses_both_local_attestations(self):
        self.assertEqual(self.offline(self.trust), (
            self.candidate.with_name("attestation.jsonl"),
            self.integration.with_name("attestation.jsonl"), self.trust))

    def test_missing_attestation_does_not_trigger_a_download(self):
        self.integration.with_name("attestation.jsonl").unlink()
        with self.assertRaisesRegex(ValueError, "Missing offline attestation for m4-manifest.json"):
            self.offline(self.trust)

    def test_root_cannot_come_from_either_input_directory(self):
        for subject in (self.candidate, self.integration):
            with self.subTest(subject=subject):
                link = self.root / (subject.stem + ".jsonl")
                link.symlink_to(subject.with_name("attestation.jsonl"))
                with self.assertRaisesRegex(ValueError, "independent trusted root"):
                    self.offline(link)
