"""Synthetic host measurements for the optional Synapse runner preflight."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.synapse_reference import preflight


class PreflightTest(unittest.TestCase):
    def test_capacity_boundaries(self):
        minimum = {"logical_cpus": 12, "available_memory_bytes": 22 * 1024**3,
                   "free_scratch_bytes": 512 * 1024**2}
        self.assertEqual(preflight.shortfalls(minimum), [])
        for key, value in minimum.items():
            for reading in (None, value - 1):
                with self.subTest(key=key, reading=reading):
                    self.assertEqual(preflight.shortfalls(minimum | {key: reading}), [key])

    def test_memory_requires_available_kib(self):
        self.assertEqual(preflight.available_bytes("MemTotal: 100 kB\nMemAvailable: 25 kB\n"), 25 * 1024)
        self.assertIsNone(preflight.available_bytes("MemTotal: 100 kB\nMemFree: 98 kB"))
        self.assertIsNone(preflight.available_bytes("MemAvailable: 100 MB"))

    def test_missing_or_rotational_storage_blocks(self):
        with patch.object(preflight, "query", side_effect=["/dev/fixture[/subvolume]", "0"]) as run:
            self.assertTrue(preflight.ssd(Path("/tmp")))
            self.assertEqual(run.call_args.args[-1], "/dev/fixture")
        for result in (None, "1", "0\n1"):
            with patch.object(preflight, "query", side_effect=["/dev/fixture", result]):
                self.assertFalse(preflight.ssd(Path("/tmp")))

    @unittest.skipUnless(preflight.platform.system() == "Linux", "Linux runner diagnostics")
    def test_unavailable_tools_report_multiple_gaps_without_exposing_paths(self):
        with TemporaryDirectory() as directory, patch.object(preflight, "query", return_value=None), \
                patch.object(preflight.shutil, "which", return_value=None):
            report = preflight.check(Path(directory) / "missing")
            self.assertFalse(report["ready"])
            for gap in ("free_scratch_bytes", "scratch_ssd", "namespaces", "otp", "postgresql"):
                self.assertIn(gap, report["blockers"])
            self.assertIn("qemu-system-x86_64", report["missing_tools"])
            self.assertNotIn(directory, json.dumps(report))

    def test_non_linux_host_is_ineligible(self):
        with patch.object(preflight.platform, "system", return_value="Darwin"):
            self.assertEqual(preflight.check(Path("/tmp"))["blockers"], ["linux_x86_64"])
