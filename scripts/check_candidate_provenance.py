"""Exercise the attestation and integrity policy on the frozen Alchemy packages."""

import argparse
from datetime import datetime, timezone
import json
from os import SEEK_END
from pathlib import Path
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory

from package_candidates import MANIFEST, REVISION, check_package, checksum, verify


REPOSITORY = "n0um3n4/alchemy"
PACKAGE_WORKFLOW = f"{REPOSITORY}/.github/workflows/candidate-packages.yml"
INTEGRATION_WORKFLOW = f"{REPOSITORY}/.github/workflows/ci.yml"


def download_bundle(subject, scratch):
    subprocess.run(["gh", "attestation", "download", subject, "--repo", REPOSITORY],
                   cwd=scratch, check=True, capture_output=True, timeout=60)
    return scratch / f"sha256:{checksum(subject)}.jsonl"


def verification_material(candidate, integration, scratch, offline_trusted_root):
    if offline_trusted_root is None:
        candidate_bundle = download_bundle(candidate, scratch)
        integration_bundle = download_bundle(integration, scratch)
        trusted_root = scratch / "trusted-root.jsonl"
        trusted_root.write_bytes(subprocess.check_output(["gh", "attestation", "trusted-root"], timeout=60))
        return candidate_bundle, integration_bundle, trusted_root

    trusted_root = offline_trusted_root.resolve(strict=True)

    def local_bundle(subject):
        directory = subject.parent.resolve()
        if trusted_root.is_relative_to(directory):
            raise ValueError("Supply an independent trusted root outside both evidence directories")
        bundle = directory / "attestation.jsonl"
        if not bundle.is_file():
            raise ValueError(f"Missing offline attestation for {subject.name}")
        return bundle

    return local_bundle(candidate), local_bundle(integration), trusted_root


def verify_subject(subject, bundle, trusted_root, workflow, source, expected_exit):
    result = subprocess.run([
        "unshare", "--user", "--map-current-user", "--net",
        "gh", "attestation", "verify", subject, "--repo", REPOSITORY,
        "--signer-workflow", workflow, "--source-ref", "refs/heads/main", "--source-digest", source,
        "--deny-self-hosted-runners", "--bundle", bundle, "--custom-trusted-root", trusted_root,
    ], capture_output=True, text=True, timeout=30)
    return {"subject_sha256": checksum(subject), "bundle_sha256": checksum(bundle),
            "expected_signer": workflow, "expected_source": source, "expected_exit": expected_exit,
            "actual_exit": result.returncode, "diagnostic": result.stderr.strip()[-1024:],
            "passed": result.returncode == expected_exit}


def check_archive_controls(packages, manifest, scratch):
    results = {}
    for product, archive in manifest["packages"].items():
        changed = scratch / archive["file"]
        copyfile(packages / archive["file"], changed)
        with changed.open("r+b") as file:
            file.seek(-1, SEEK_END)
            last_byte = file.read(1)
            file.seek(-1, SEEK_END)
            file.write(bytes([last_byte[0] ^ 1]))
        error = None
        try:
            check_package(scratch, manifest, product)
        except ValueError as failure:
            error = str(failure)
        results[product] = {"verified_sha256": archive["sha256"], "modified_sha256": checksum(changed),
                            "diagnostic": error, "passed": error == f"incorrect archive digest for {product}"}
    return results


def main(packages, integration, source, output, offline_trusted_root=None):
    if not REVISION.fullmatch(source):
        raise SystemExit("Supply the full frozen source commit")
    candidate = packages / MANIFEST
    with TemporaryDirectory(prefix="alchemy-provenance-") as directory:
        scratch = Path(directory)
        candidate_bundle, integration_bundle, trusted_root = verification_material(
            candidate, integration, scratch, offline_trusted_root)
        changed_manifest = scratch / MANIFEST
        changed_manifest.write_bytes(candidate.read_bytes() + b"\n")
        controls = {
            "candidate_manifest": (candidate, candidate_bundle, PACKAGE_WORKFLOW, source, 0),
            "integration_manifest": (integration, integration_bundle, INTEGRATION_WORKFLOW, source, 0),
            "wrong_workflow": (integration, integration_bundle, PACKAGE_WORKFLOW, source, 1),
            "wrong_source": (candidate, candidate_bundle, PACKAGE_WORKFLOW, "0" * len(source), 1),
            "modified_manifest": (changed_manifest, candidate_bundle, PACKAGE_WORKFLOW, source, 1),
        }
        attestations = {name: verify_subject(subject, bundle, trusted_root, workflow, revision, expected_exit)
                        for name, (subject, bundle, workflow, revision, expected_exit) in controls.items()}
        archives = {}
        if attestations["candidate_manifest"]["passed"]:
            manifest = verify(packages)
            if manifest["source_commit"] != source:
                raise ValueError("The manifest build identity differs from the verified source")
            archives = check_archive_controls(packages, manifest, scratch)
        report = {
            "source_commit": source, "verified_at": datetime.now(timezone.utc).isoformat(),
            "gh_version": subprocess.check_output(["gh", "--version"], text=True, timeout=10).splitlines()[0],
            "trusted_root_sha256": checksum(trusted_root), "attestations": attestations, "archives": archives,
            "passed": all(item["passed"] for item in attestations.values())
            and len(archives) == 5 and all(item["passed"] for item in archives.values()),
        }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    if not report["passed"]:
        raise SystemExit(f"Candidate provenance controls failed. See {output}")
    print("Verified both attestations and rejected the wrong signer, wrong source and modified bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", type=Path, help="directory of the five attested candidate archives")
    parser.add_argument("integration_manifest", type=Path, help="attested hosted CI manifest from the same source")
    parser.add_argument("source_commit", help="full frozen source commit")
    parser.add_argument("--offline-trusted-root", type=Path,
                        help="use this independent root and attestation.jsonl next to each manifest without downloads")
    parser.add_argument("--output", type=Path, default=Path("dist/m5-candidate-provenance.json"))
    args = parser.parse_args()
    main(args.packages.resolve(), args.integration_manifest.resolve(), args.source_commit, args.output,
         args.offline_trusted_root)
