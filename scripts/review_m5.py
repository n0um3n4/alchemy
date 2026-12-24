"""Replay recorded M5 evidence offline. This tool never issues an approval."""
from pathlib import Path, PurePosixPath
import re

from check_candidate_provenance import INTEGRATION_WORKFLOW, PACKAGE_WORKFLOW, verify_subject
from demo import checked_json
from package_candidates import MANIFEST, PRODUCT_FILES, REVISION, checksum, require, verify
from plan import CHECKS


class Inventory:
    """Only resolve report references through a separately pinned checksum list."""

    def __init__(self, root, pin):
        self.root = root
        self.pin = pin
        sums = root / "SHA256SUMS"
        require(root.is_dir() and not root.is_symlink() and not sums.is_symlink() and sums.is_file()
                and sums.stat().st_size <= 1024 * 1024 and checksum(sums) == pin, "Inventory digest mismatch")
        self.files = {}
        for line in sums.read_text(encoding="ascii").splitlines():
            match = re.fullmatch(r"([a-f0-9]{64})  ([A-Za-z0-9_./-]+)", line)
            require(match, "Malformed checksum entry")
            digest, name = match.groups()
            path = PurePosixPath(name)
            require(not path.is_absolute() and ".." not in path.parts and name == str(path)
                    and name not in self.files and name != sums.name, "Invalid inventory path")
            self.files[name] = digest

        remaining = set(self.files)
        for path in root.rglob("*"):
            require(not path.is_symlink(), "Linked inventory entry")
            if path.is_dir() or path == sums:
                continue
            name = path.relative_to(root).as_posix()
            require(name in remaining and path.is_file() and checksum(path) == self.files[name],
                    "Unexpected or changed inventory file")
            remaining.remove(name)
        require(self.files and not remaining, "Incomplete inventory")

    def reference(self, entry, expected=None):
        name = entry["path"]
        require(name in self.files and self.files[name] == entry["sha256"]
                and (expected is None or name == expected), "Evidence reference mismatch")
        return name

    def load(self, name):
        require(name in self.files, "Unlisted evidence")
        return checked_json((self.root / name).read_bytes(), "review record")

    def evidence(self, entry):
        names = [self.reference(ref) for ref in entry["evidence"]]
        require(names and len(set(names)) == len(names), "Missing or repeated evidence")
        return names


def signed_subject(bundle, trust, entry, name, source, workflow):
    require(REVISION.fullmatch(source), "Invalid frozen revision")
    path = bundle.reference(entry["manifest"], name)
    attestation = bundle.reference(entry["attestation"], str(PurePosixPath(name).with_name("attestation.jsonl")))
    result = verify_subject(bundle.root / path, bundle.root / attestation, trust, workflow, source, 0)
    require(result["passed"], "Offline attestation verification failed")
    return bundle.load(path)


def package_sets(bundle, suite, trust):
    sets = suite["package_sets"]
    require(set(sets) == {"candidate", "previous", "earlier"}
            and len({item["commit"] for item in sets.values()}) == 3, "Expected three distinct package sets")
    images = {}
    for role, item in sets.items():
        prefix = f"packages/{role}"
        subject = f"{prefix}/{MANIFEST}"
        manifest = signed_subject(bundle, trust, item, subject, item["commit"], PACKAGE_WORKFLOW)
        require(manifest["source_commit"] == item["commit"] and set(item["archives"]) == set(PRODUCT_FILES),
                "Package set identity mismatch")
        verify(bundle.root / prefix)
        for product, package in manifest["packages"].items():
            archive = bundle.reference(item["archives"][product], f"{prefix}/{package['file']}")
            require(bundle.files[archive] == package["sha256"], "Wrong archive in package set")
        package = manifest["packages"]["ackcident"]
        members = package["members"]
        images[role] = {"source_commit": item["commit"], "manifest_sha256": bundle.files[subject],
                        "archive_sha256": package["sha256"], "controller_sha256": members["bin/ackcident"]["sha256"],
                        "worker_sha256": members["libexec/ackcident_lab"]["sha256"],
                        "schema_sha256": members["priv/lab.sql"]["sha256"]}
    return images


def product_records(bundle, suite, manifest):
    packages = {name: package["sha256"] for name, package in manifest["packages"].items()}
    digest = bundle.files[f"packages/candidate/{MANIFEST}"]
    require(suite["component"] == "suite" and suite["status"] == "review_pending"
            and suite["commit"] == manifest["source_commit"]
            and suite["build_sha256"] == digest and suite["packages"] == packages
            and set(suite["product_bundles"]) == set(PRODUCT_FILES), "Wrong suite candidate")
    states, evidence = {}, {}
    for name, item in suite["product_bundles"].items():
        record = bundle.load(bundle.reference(item, f"{name}.json"))
        binary = manifest["packages"][name]["members"][f"bin/{name}"]["sha256"]
        require(record["component"] == name and record["status"] == "review_pending"
                and record["commit"] == suite["commit"]
                and record["build_sha256"] == packages[name] and record["executable_sha256"] == binary,
                "Product identity differs from package")
        require(set(record["checks"]) == CHECKS, "Unexpected gate inventory")
        states[name], evidence[name] = {}, {}
        for gate, check in record["checks"].items():
            require(check["status"] in ("verified", "review_pending", "blocked"), "Unknown draft check status")
            states[name][gate] = check["status"]
            evidence[name][gate] = bundle.evidence(check)
        require(record["candidate_manifest"] == suite["candidate_manifest"]
                and record["provenance_verification"] == suite["provenance_verification"],
                "Product provenance differs from suite")
    require(bundle.files[bundle.reference(suite["candidate_manifest"])] == digest, "Manifest copy mismatch")
    bundle.reference(suite["provenance_verification"])
    bundle.evidence(suite["rebuild_comparison"])
    return states, evidence
