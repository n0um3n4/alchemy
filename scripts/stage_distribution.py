"""Prepare or verify an offline qualification copy. No release signing or promotion."""
import argparse
from dataclasses import dataclass
from pathlib import Path
import re
from shutil import copyfile
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from check_candidate_provenance import PACKAGE_WORKFLOW, verify_subject
from check_source_archive import audit_archive, snapshot
from demo import scan
from package_candidates import (MANIFEST, MAX_PACKAGE_BYTES, PRODUCT_FILES, REVISION, ROOT,
                                archive_name, checksum, require, verify)


NOTES = ROOT / "docs/operations/candidate-handoff.md"
MEMBERS = ("INSTALL.md", "bom.cdx.json")


@dataclass(frozen=True)
class Identity:
    source: str
    manifest: str
    trust: Path

    def check(self, directory):
        require(REVISION.fullmatch(self.source), "Supply the full frozen source revision")
        require(re.fullmatch("[a-f0-9]{64}", self.manifest), "Supply the frozen manifest SHA-256")
        require(self.trust.is_file() and not self.trust.resolve().is_relative_to(directory.resolve()),
                "Use a separate trust root")
        require(directory.is_dir() and not directory.is_symlink(), "Use a local directory")

    def package_files(self):
        return {MANIFEST, "attestation.jsonl",
                *(archive_name(name, self.source) for name in PRODUCT_FILES)}

    def files(self):
        return self.package_files() | {"REVIEW.md", "alchemy-source.tar"} | {
            f"{product}-{member}" for product in PRODUCT_FILES for member in MEMBERS}


def regular(path):
    require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= MAX_PACKAGE_BYTES,
            "Expected a bounded regular file")


def inventory(directory, identity):
    # Derive every path locally. Never interpret filenames from a downloaded checksum file.
    lines = []
    for name in sorted(identity.files()):
        regular(directory / name)
        lines.append(f"{checksum(directory / name)}  {name}\n")
    return "".join(lines).encode()


def verify_packages(directory, identity):
    subject = directory / MANIFEST
    require(checksum(subject) == identity.manifest, "Unexpected manifest digest")
    signature = verify_subject(subject, directory / "attestation.jsonl", identity.trust,
                               PACKAGE_WORKFLOW, identity.source, 0)
    require(signature["passed"], "Offline package attestation failed")
    manifest = verify(directory)
    require(manifest["source_commit"] == identity.source, "Wrong source revision")
    return manifest


def check_members(directory, manifest):
    for product, record in manifest["packages"].items():
        for name in MEMBERS:
            require(checksum(directory / f"{product}-{name}") == record["members"][name]["sha256"],
                    "Exported member differs from the verified package")


def assemble(packages, output, identity):
    identity.check(packages)
    require(not output.exists() and not output.is_symlink(), "Select a new output directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".qualification-") as temp:
        directory = Path(temp) / "stage"
        directory.mkdir(mode=0o700)
        for name in identity.package_files():
            regular(packages / name)
            copyfile(packages / name, directory / name)
        manifest = verify_packages(directory, identity)
        for product, record in manifest["packages"].items():
            with tarfile.open(directory / record["file"], mode="r:gz") as archive:
                for member in MEMBERS:
                    (directory / f"{product}-{member}").write_bytes(archive.extractfile(member).read())
        check_members(directory, manifest)
        data = snapshot(identity.source)
        audit_archive(data, identity.source)
        (directory / "alchemy-source.tar").write_bytes(data)
        regular(NOTES)
        notes = NOTES.read_bytes()
        scan(notes, "review notes")
        (directory / "REVIEW.md").write_bytes(notes)
        sums = directory / "SHA256SUMS"
        sums.write_bytes(inventory(directory, identity))
        digest = checksum(sums)
        directory.rename(output)
    return digest


def verify_copy(directory, identity, expected):
    identity.check(directory)
    names = identity.files() | {"SHA256SUMS"}
    require({file.name for file in directory.iterdir()} == names, "Unexpected distribution file set")
    sums = directory / "SHA256SUMS"
    regular(sums)
    require(checksum(sums) == expected and inventory(directory, identity) == sums.read_bytes(),
            "Distribution inventory mismatch")
    manifest = verify_packages(directory, identity)
    check_members(directory, manifest)
    audit_archive((directory / "alchemy-source.tar").read_bytes(), identity.source)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="local qualification copy")
    parser.add_argument("--source", required=True, help="expected full Git revision")
    parser.add_argument("--manifest-sha256", required=True, help="expected candidate manifest digest")
    parser.add_argument("--trusted-root", type=Path, required=True, help="independent gh trust material")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--assemble-from", type=Path, help="verified package directory with attestation.jsonl")
    action.add_argument("--verify", metavar="SHA256", help="independently recorded SHA-256 of SHA256SUMS")
    args = parser.parse_args()
    identity = Identity(args.source, args.manifest_sha256, args.trusted_root)
    if args.assemble_from:
        digest = assemble(args.assemble_from, args.directory, identity)
        print(f"Prepared qualification copy. Keep this SHA256SUMS digest separately.\n{digest}")
    else:
        verify_copy(args.directory, identity, args.verify)
        print(f"Verified qualification copy for {identity.source}. Release signatures still required.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Qualification copy blocked ({error})") from None
