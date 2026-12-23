"""Map advisory results to exact synthetic packages without contacting OSV."""

from io import BytesIO
import json
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    from scripts import check_candidate_advisories as advisories


class AdvisoryTest(unittest.TestCase):
    shared = "pkg:hex/example@1.0.0"
    other = "pkg:hex/example@2.0.0"
    match = {"id": "fixture-1", "modified": "2026-01-01T00:00:00Z"}

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.output = self.directory / "report.json"
        self.packages = {}
        for product, version in [("one", self.shared), ("two", self.shared), ("three", self.other)]:
            path = self.directory / f"{product}.tar.gz"
            payload = json.dumps({"components": [{"purl": version}], "name": product}).encode()
            with tarfile.open(path, "w:gz") as archive:
                info = tarfile.TarInfo("bom.cdx.json")
                info.size = len(payload)
                archive.addfile(info, BytesIO(payload))
            self.packages[product] = {"file": path.name, "sha256": advisories.checksum(path)}
        manifest = {"packages": self.packages, "source_commit": "a" * 64}
        (self.directory / advisories.MANIFEST).write_text(json.dumps(manifest))
        self.enterContext(patch.object(advisories, "verify", return_value=manifest))

    def test_shared_version_queried_once_and_bound_to_both_archives(self):
        with patch.object(advisories, "query", return_value=[{"vulns": [self.match]}, {}]) as query:
            advisories.main(self.directory, self.output)
        query.assert_called_once_with([{"package": {"purl": p}} for p in [self.shared, self.other]])
        report = json.loads(self.output.read_text())
        self.assertTrue(report["scan_completed"])
        self.assertEqual(report["public_advisories"], {self.shared: [self.match]})
        self.assertEqual(report["matched_packages"], {
            self.shared: {p: self.packages[p]["sha256"] for p in ["one", "two"]}})

    def test_interrupted_scan_keeps_known_matches_and_remains_incomplete(self):
        replies = [[{"vulns": [self.match]}, {"next_page_token": "page"}], TimeoutError()]
        with patch.object(advisories, "query", side_effect=replies), self.assertRaises(TimeoutError):
            advisories.main(self.directory, self.output)
        report = json.loads(self.output.read_text())
        self.assertFalse(report["scan_completed"])
        self.assertEqual(set(report["matched_packages"][self.shared]), {"one", "two"})
