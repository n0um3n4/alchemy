"""Audit a Git source snapshot before sharing it with reviewers."""

import io
import json
from pathlib import PurePosixPath
import re
import subprocess
import tarfile

from demo import ROOT, checked_json


CACHE_DIRS = {"target", "_build", ".venv", "__pycache__", "dist", ".cache", ".local"}
MODEL_SUFFIXES = {".ggml", ".gguf", ".onnx", ".safetensors", ".pt", ".pth"}


def snapshot(revision):
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", revision):
        raise ValueError("Supply a full source revision")
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-c", "tar.umask=0002", "archive", "--format=tar", revision],
        cwd=ROOT, timeout=60)


def audit_archive(data, revision):
    with tarfile.open(mode="r:", fileobj=io.BytesIO(data)) as archive:
        if archive.pax_headers.get("comment") != revision:
            raise ValueError("Source archive revision mismatch")
        names, files = set(), set()
        for member in archive:
            path = PurePosixPath(member.name)
            if (not path.parts or path.is_absolute() or ".." in path.parts
                    or str(path) != member.name or member.name in names
                    or not (member.isdir() or member.type == tarfile.REGTYPE)
                    or CACHE_DIRS.intersection(path.parts)
                    or path.suffix.lower() in MODEL_SUFFIXES
                    or path.name == ".env" or path.name.startswith(".env.")
                    or path.parts[:2] == ("elixir", "deps")):
                raise ValueError("Unexpected source archive entry")
            names.add(member.name)
            if member.isdir():
                continue
            files.add(member.name)
            if path.parts[:2] == ("examples", "duplication") and path.suffix == ".json":
                with archive.extractfile(member) as fixture:
                    checked_json(fixture.read(), str(path))
        if not {"LICENSE", "Cargo.lock", "requirements-dev.txt"} <= files:
            raise ValueError("Source archive is missing its license or dependency manifests")
        return len(files)


def list_rust_licenses():
    if subprocess.run(["git", "diff", "--quiet", "HEAD", "--", "Cargo.lock", "*.toml"], cwd=ROOT).returncode:
        raise SystemExit("Commit Cargo manifest changes before auditing the source snapshot")
    data = subprocess.check_output(["cargo", "metadata", "--locked", "--format-version", "1"], cwd=ROOT)
    for package in sorted(json.loads(data)["packages"], key=lambda item: (item["name"], item["version"])):
        declared = package["license"] or package["license_file"]
        if not declared:
            raise SystemExit(f"Missing declared license for {package['name']}")
        print(package["name"], package["version"], declared)


if __name__ == "__main__":
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    print(f"Source archive {revision}: {audit_archive(snapshot(revision), revision)} files audited")
    list_rust_licenses()
