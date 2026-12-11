"""Audit the starter source snapshot without writing a distribution archive."""

import io
import json
from pathlib import PurePosixPath
import subprocess
import tarfile

from check_fixture_data import scan
from demo import ROOT


CACHE_DIRS = {"target", "_build", ".venv", "__pycache__", "dist", ".cache", ".local"}
MODEL_SUFFIXES = {".ggml", ".gguf", ".onnx", ".safetensors", ".pt", ".pth"}


def audit_archive():
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    data = subprocess.check_output(["git", "archive", revision], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        files = [member for member in archive if not member.isdir()]
        names = {member.name for member in files}
        if not {"LICENSE", "Cargo.lock", "requirements-dev.txt"} <= names:
            raise SystemExit("Source archive is missing its license or dependency manifests")
        for member in files:
            path = PurePosixPath(member.name)
            if (not member.isfile() or CACHE_DIRS.intersection(path.parts)
                    or path.suffix.lower() in MODEL_SUFFIXES
                    or path.name == ".env" or path.name.startswith(".env.")
                    or path.parts[:2] == ("elixir", "deps")):
                raise SystemExit(f"Unexpected source archive entry: {path}")
            if path.parts[:2] == ("examples", "duplication") and path.suffix == ".json":
                with archive.extractfile(member) as fixture:
                    scan(fixture.read(), str(path))
    print(f"Source archive {revision}: {len(files)} files audited")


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
    audit_archive()
    list_rust_licenses()
