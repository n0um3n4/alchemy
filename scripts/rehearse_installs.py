"""Exercise both MCP profiles on a verified local copy in ten disposable sandboxes."""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from demo import checked_json
from package_candidates import ROOT, checksum, encoded, require
from stage_distribution import Identity, verify_copy


PROFILES = ("2025-11-25", "2026-07-28")


def executable_digests(package):
    return {Path(name).name: details["sha256"] for name, details in package["members"].items()
            if name.startswith(("bin/", "libexec/"))}


def validate_install(raw, product, version, package):
    report = checked_json(raw, "install transcript")
    require(b"synthetic_m5_reference_marker" not in raw, "Unredacted install transcript")
    expected = executable_digests(package)
    require(report["product"] == product and report["protocol_version"] == version
            and report["package_sha256"] == package["sha256"] and report["installed_sha256"] == expected,
            "Installed build or profile mismatch")
    require(report["exit_code"] == 0 and report["uninstall"]["package_removed"] is True
            and report["uninstall"]["owned_state_preserved"] is True, "Unverified uninstall")
    return report


def install(directory, product, version, package, reports):
    with TemporaryDirectory(prefix="alchemy-install-report-") as temp:
        output = Path(temp) / "install.json"
        subprocess.run([
            "unshare", "--user", "--map-current-user", "--net", "--pid", "--fork", "--mount-proc",
            "--kill-child", sys.executable, "-E", "-B", ROOT / "scripts/test_m2_install.py", product,
            "--packages", directory, "--protocol-version", version, "--output", output,
        ], check=True, timeout=120)
        raw = output.read_bytes()
    report = validate_install(raw, product, version, package)
    name = f"{version}-{product}.json"
    with (reports / name).open("xb") as file:
        file.write(raw)
    return {"product": product, "protocol": version, "tool": report["tool"], "package_sha256": package["sha256"],
            "transcript": name, "sha256": sha256(raw).hexdigest()}


def rehearse(directory, identity, inventory, reports):
    require(not reports.exists() and not reports.is_symlink()
            and not reports.resolve().is_relative_to(directory.resolve()),
            "Use a new report directory outside the distribution")
    manifest = verify_copy(directory, identity, inventory)
    require(sorted(manifest["mcp_versions"]) == list(PROFILES), "Unexpected MCP profiles")
    reports.mkdir(mode=0o700, parents=True)
    runs = [install(directory, product, version, package, reports)
            for version in PROFILES for product, package in sorted(manifest["packages"].items())]
    verify_copy(directory, identity, inventory)
    summary = {"stage": "qualification", "source_commit": identity.source, "manifest_sha256": identity.manifest,
               "inventory_sha256": inventory, "trusted_root_sha256": checksum(identity.trust), "runs": runs}
    with (reports / "summary.json").open("xb") as file:
        file.write(encoded(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--trusted-root", required=True, type=Path)
    parser.add_argument("--inventory-sha256", required=True)
    parser.add_argument("--reports", required=True, type=Path)
    args = parser.parse_args()
    identity = Identity(args.source, args.manifest_sha256, args.trusted_root)
    rehearse(args.directory, identity, args.inventory_sha256, args.reports)
    print("Verified both profiles and retained state for all five qualification packages.")
