"""The rollback preflight must preserve the original canary even on failure."""
import io
from contextlib import redirect_stderr
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    import test_ack_rollback as rollback


class RollbackArgumentsTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.manifest = root / rollback.MANIFEST
        self.manifest.write_bytes(b"previous")
        self.first = root / "ack-3-canary.json"
        self.first.write_bytes(b"canary")
        self.common = ["--pool", "second", "--candidate-packages", "candidate",
                       "--rabbitmq-root", "broker", "--namespace", "sandbox"]
        self.previous = ["rollback", *self.common, "--first-pool-report", str(self.first),
                         "--previous-packages", str(root)]
        self.pinned = self.previous + ["--previous-manifest-sha256", rollback.checksum(self.manifest)]

    def reject(self, args):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            rollback.parse_args(args)
        self.assertEqual(error.exception.code, 2)

    def test_canary_uses_original_default_without_prior(self):
        args = rollback.parse_args(["canary", *self.common])
        self.assertEqual(args.output, Path("dist/ack-3-canary.json"))

    def test_rollback_requires_the_verified_prior_pin(self):
        self.reject(self.previous)
        for value in ("short", "A" * 64, "0" * 64):
            self.reject([*self.previous, "--previous-manifest-sha256", value])
        args = rollback.parse_args(self.pinned)
        self.assertEqual(args.output, Path("dist/ack-3-rollback.json"))
        self.manifest.write_bytes(b"changed")
        self.reject(self.pinned)

    def test_first_pool_input_cannot_be_an_output_or_staging_file(self):
        self.reject([*self.pinned, "--output", str(self.first)])
        other = self.first.with_name("alias.json")
        other.symlink_to(self.first)
        self.reject([*self.pinned, "--output", str(other)])
        other.with_suffix(".next").hardlink_to(self.first)
        other.unlink()
        self.reject([*self.pinned, "--output", str(other)])
        self.assertEqual(self.first.read_bytes(), b"canary")
