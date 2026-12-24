"""Rehearse frozen source checks against synthetic tar members."""
import io
import sys
import tarfile
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    from scripts import check_source_archive as source


REVISION = "1" * 64


def snapshot(extra=None, kind=tarfile.REGTYPE):
    data = io.BytesIO()
    with tarfile.open(mode="w", fileobj=data, pax_headers={"comment": REVISION}) as archive:
        for name in ("LICENSE", "requirements-dev.txt", "Cargo.lock"):
            archive.addfile(tarfile.TarInfo(name))
        if extra:
            member = tarfile.TarInfo(extra)
            member.type = kind
            archive.addfile(member)
    return data.getvalue()


class SourceTest(unittest.TestCase):
    def test_source_identity_and_contents(self):
        self.assertEqual(source.audit_archive(snapshot(), REVISION), 3)
        with self.assertRaisesRegex(ValueError, "revision"):
            source.audit_archive(snapshot(), "2" * 64)

    def test_unexpected_members(self):
        for extra in ("Cargo.lock", "target/binary", "model.gguf", ".env.test", "../escape", "/root"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                source.audit_archive(snapshot(extra), REVISION)
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                source.audit_archive(snapshot("unexpected", kind), REVISION)
