"""Assemble and verify the five independently installable Alchemy candidate archives."""

import argparse
from collections import deque
import gzip
from hashlib import file_digest, sha256
import io
import json
from pathlib import Path, PurePosixPath
import platform
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
RUST_PRODUCTS = {"ackcident", "paradox", "entropy"}
ELIXIR_PRODUCTS = {"ackcident", "blackbox", "synapse"}
SYNAPSE_MIGRATIONS = ("leases.sql", "effects.sql", "diagnostics.sql")
PRODUCT_FILES = {
    "ackcident": {
        "bin/ackcident": "target/release/ackcident",
        "libexec/ackcident_lab": "elixir/ackcident/ackcident_lab",
        "priv/lab.sql": "elixir/ackcident/priv/lab.sql",
    },
    "paradox": {
        "bin/paradox": "target/release/paradox",
        "examples/duplication/art_history.json": "examples/duplication/art_history.json",
    },
    "blackbox": {
        "bin/blackbox": "elixir/blackbox/blackbox",
        "examples/duplication/art_source.json": "examples/duplication/art_source.json",
    },
    "entropy": {"bin/entropy": "target/release/entropy"},
    "synapse": {
        "bin/synapse": "elixir/synapse/synapse",
        **{f"priv/{file}": f"elixir/synapse/priv/{file}" for file in (
            "submissions.sql", *SYNAPSE_MIGRATIONS, "local_model.py",
        )},
    },
}
PLATFORM = "linux-x86_64"
REVISION = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
MANIFEST = "candidate-manifest.json"
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_PACKAGE_BYTES = 128 * 1024 * 1024


def checked_output(*command):
    return subprocess.check_output(command, cwd=ROOT, timeout=60).decode().strip()


def encoded(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def checksum(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def rust_metadata():
    metadata = json.loads(checked_output(
        "cargo", "metadata", "--locked", "--format-version", "1",
        "--filter-platform", "x86_64-unknown-linux-gnu",
    ))
    return ({package["id"]: package for package in metadata["packages"]},
            {node["id"]: node["deps"] for node in metadata["resolve"]["nodes"]})


def rust_packages(product, metadata):
    packages, dependencies = metadata
    todo = deque([next(identity for identity, package in packages.items()
                      if package["name"] == product and package["source"] is None)])
    seen = set()
    while todo:
        identity = todo.popleft()
        if identity in seen:
            continue
        seen.add(identity)
        package = packages[identity]
        todo.extend(dep["pkg"] for dep in dependencies[identity]
                    if any(kind["kind"] != "dev" for kind in dep["dep_kinds"]))
        if package["source"] is not None:
            yield {
                "name": package["name"], "version": package["version"], "ecosystem": "cargo",
                "licenses": [{"expression": package["license"]}] if package["license"] else [],
                "directory": Path(package["manifest_path"]).parent,
            }


def hex_packages(product):
    output = checked_output("elixir", "scripts/hex_package_inventory.exs", str(ROOT / "elixir" / product))
    for package in json.loads(output):
        yield {
            **package, "ecosystem": "hex", "directory": Path(package["directory"]),
            "licenses": [{"license": {"name": name}} for name in package["licenses"]],
        }


def component(package):
    identity = f"pkg:{package['ecosystem']}/{package['name']}@{package['version']}"
    value = {
        "type": "library", "bom-ref": identity, "purl": identity,
        "name": package["name"], "version": package["version"],
    }
    if package["licenses"]:
        value["licenses"] = package["licenses"]
    if "sha256" in package:
        value["hashes"] = [{"alg": "SHA-256", "content": package["sha256"]}]
    return value


def licenses(package):
    directory = package["directory"]
    names = ("license", "licence", "copying", "notice", "copyright", "unlicense")
    for path in sorted(directory.iterdir()):
        if path.is_file() and path.name.lower().startswith(names):
            yield path


def contents(product, metadata, revision):
    paths = PRODUCT_FILES[product]
    payload = {name: (ROOT / source).read_bytes() for name, source in paths.items()}
    payload["LICENSE"] = (ROOT / "LICENSE").read_bytes()
    payload["INSTALL.md"] = (ROOT / f"docs/operations/packages/{product}.md").read_bytes()
    payload["BUILD.json"] = encoded({"product": product, "source_commit": revision, "platform": PLATFORM})
    dependencies = list(rust_packages(product, metadata)) if product in RUST_PRODUCTS else []
    if product in ELIXIR_PRODUCTS:
        dependencies.extend(hex_packages(product))
    for package in dependencies:
        prefix = f"licenses/{package['ecosystem']}/{package['name']}-{package['version']}"
        for path in licenses(package):
            payload[f"{prefix}/{path.name}"] = path.read_bytes()
    inventory = {
        "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
        "metadata": {"component": {"type": "application", "name": f"alchemy-{product}", "version": revision}},
        "components": sorted((component(item) for item in dependencies), key=lambda item: item["purl"]),
    }
    payload["bom.cdx.json"] = encoded(inventory)
    return payload


def member_mode(name):
    return 0o755 if name.startswith(("bin/", "libexec/")) or name == "priv/local_model.py" else 0o644


def write_archive(path, payload):
    with path.open("xb") as output, gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for name, raw in sorted(payload.items()):
                item = tarfile.TarInfo(name)
                item.mode = member_mode(name)
                item.size = len(raw)
                archive.addfile(item, io.BytesIO(raw))


def archive_name(product, revision):
    return f"alchemy-{product}-{revision[:12]}-{PLATFORM}.tar.gz"


def build(output):
    require(platform.system() == "Linux" and platform.machine() == "x86_64", "expected Linux x86-64")
    require(not checked_output("git", "status", "--porcelain", "--untracked-files=no"), "tracked build input changed")
    revision = checked_output("git", "rev-parse", "HEAD")
    require(REVISION.fullmatch(revision), "invalid source revision")
    metadata = rust_metadata()
    output.mkdir(parents=True, exist_ok=True)
    require(not any(output.iterdir()), "use a fresh package directory")
    manifest = {
        "schema_version": 1, "stage": "qualification", "platform": PLATFORM,
        "source_commit": revision, "license": "Unlicense", "libc": list(platform.libc_ver()),
        "mcp_versions": ["2025-11-25", "2026-07-28"], "artifact_schema_version": 1,
        "packages": {},
    }
    with TemporaryDirectory(prefix=".packaging-", dir=output) as directory:
        staging = Path(directory)
        for product in PRODUCT_FILES:
            payload = contents(product, metadata, revision)
            filename = archive_name(product, revision)
            archive = staging / filename
            write_archive(archive, payload)
            manifest["packages"][product] = {
                "file": filename, "sha256": checksum(archive), "bytes": archive.stat().st_size,
                "members": {name: {"sha256": sha256(raw).hexdigest(), "bytes": len(raw), "mode": member_mode(name)}
                            for name, raw in payload.items()},
            }
        (staging / MANIFEST).write_bytes(encoded(manifest))
        verify(staging)
        for product in manifest["packages"].values():
            (staging / product["file"]).rename(output / product["file"])
        (staging / MANIFEST).rename(output / MANIFEST)
    print(f"Prepared five qualification packages for {revision}")


def package_manifest(directory):
    path = directory / MANIFEST
    require(not path.is_symlink() and path.stat().st_size <= 1024 * 1024, "invalid manifest file")
    manifest = json.loads(path.read_bytes())
    require(manifest["schema_version"] == 1 and manifest["stage"] == "qualification", "invalid manifest revision")
    require(manifest["platform"] == PLATFORM and REVISION.fullmatch(manifest["source_commit"]), "invalid build identity")
    require(set(manifest["packages"]) == set(PRODUCT_FILES), "incorrect candidate package set")
    return manifest


def allowed_member(product, name):
    path = PurePosixPath(name)
    if path.is_absolute() or name != path.as_posix() or ".." in path.parts:
        return False
    return (name in PRODUCT_FILES[product] or name in {"LICENSE", "INSTALL.md", "BUILD.json", "bom.cdx.json"}
            or len(path.parts) == 4 and path.parts[0] == "licenses" and path.parts[1] in {"cargo", "hex"})


def check_package(directory, manifest, product, destination=None):
    record = manifest["packages"][product]
    require(record["file"] == archive_name(product, manifest["source_commit"]), f"invalid archive name for {product}")
    archive = directory / record["file"]
    require(not archive.is_symlink() and 0 < archive.stat().st_size == record["bytes"] <= MAX_PACKAGE_BYTES,
            f"invalid archive size for {product}")
    require(checksum(archive) == record["sha256"], f"incorrect archive digest for {product}")
    expected = record["members"]
    required = set(PRODUCT_FILES[product]) | {"LICENSE", "INSTALL.md", "BUILD.json", "bom.cdx.json"}
    require(required <= set(expected) and sum(value["bytes"] for value in expected.values()) <= MAX_PACKAGE_BYTES,
            f"invalid manifest members for {product}")
    seen = set()
    with tarfile.open(archive, "r|gz") as contents:
        for item in contents:
            name = item.name
            require(name in expected and name not in seen and allowed_member(product, name), f"invalid member {name!r}")
            entry = expected[name]
            require(item.type == tarfile.REGTYPE and 0 < item.size == entry["bytes"] <= MAX_MEMBER_BYTES
                    and item.mode == entry["mode"] == member_mode(name), f"invalid member metadata for {name!r}")
            payload = contents.extractfile(item).read()
            require(len(payload) == item.size and sha256(payload).hexdigest() == entry["sha256"],
                    f"incorrect member digest for {name!r}")
            if name == "BUILD.json":
                require(json.loads(payload) == {"product": product, "source_commit": manifest["source_commit"],
                                                "platform": PLATFORM}, f"incorrect embedded identity for {product}")
            if destination is not None:
                output = destination / name
                output.parent.mkdir(parents=True, exist_ok=True)
                with output.open("xb") as file:
                    file.write(payload)
                output.chmod(item.mode)
            seen.add(name)
    require(seen == set(expected), f"incomplete archive for {product}")


def verify(directory):
    manifest = package_manifest(directory)
    for product in PRODUCT_FILES:
        check_package(directory, manifest, product)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "verify"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.action == "build":
        build(args.directory)
    else:
        manifest = verify(args.directory)
        print(f"Verified five package archives for {manifest['source_commit']}")


if __name__ == "__main__":
    main()
