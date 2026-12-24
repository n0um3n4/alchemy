"""Replay recorded M5 evidence offline. This tool never issues an approval."""
from pathlib import Path, PurePosixPath
import re

from check_candidate_provenance import INTEGRATION_WORKFLOW, PACKAGE_WORKFLOW, verify_subject
from demo import checked_json
from package_candidates import MANIFEST, PRODUCT_FILES, REVISION, checksum, require, verify
from plan import CHECKS
from rehearse_installs import PROFILES, executable_digests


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


def by_name(paths):
    result = {Path(path).name: path for path in paths}
    require(len(result) == len(paths), "Ambiguous evidence name")
    return result


def compare_builds(manifest, local, hosted):
    expected = {name: package["members"][f"bin/{name}"]["sha256"]
                for name, package in manifest["packages"].items()}
    expected["ack_worker"] = manifest["packages"]["ackcident"]["members"]["libexec/ackcident_lab"]["sha256"]
    require(local["commit"] == hosted["commit"] == manifest["source_commit"]
            and local["binaries"] == expected and set(hosted["binaries"]) == set(expected)
            and local["contracts"] == hosted["contracts"]
            and local["acceptance_script"] == hosted["acceptance_script"], "Integration build mismatch")
    return sorted(name for name, digest in expected.items() if hosted["binaries"][name] != digest)


def check_pairs(pairs, manifest):
    directions = [("candidate", "candidate"), ("beta", "candidate"), ("candidate", "beta")]
    expected = {(name, version, client, server) for name in PRODUCT_FILES
                for version in PROFILES for client, server in directions}
    for case in pairs:
        name = case["product"]
        key = (name, case["protocol_version"], case["client"], case["server"])
        require(key in expected and case["exit_code"] == 0, "Duplicate or unsuccessful compatibility case")
        expected.remove(key)
        if case["server"] == "candidate":
            require(case["installed_sha256"] == executable_digests(manifest["packages"][name]),
                    "Wrong candidate executable in compatibility case")
    require(not expected, "Missing compatibility cases")


def check_acceptance(report):
    trials = report["trials"]
    control = report["otp_control"]
    require(report["trial_pairs"] == len(trials) == 30, "Incomplete integration workload")
    for position, row in enumerate([*trials, control]):
        backend, index = ("otp", 0) if position == 30 else ("rabbitmq", position)
        require(row["backend"] == backend and row["scope"] == f"{backend}_{index}"
                and row["seed"] == 7 + index and row["protocol"] == PROFILES[1 - index % 2],
                "Unexpected integration input")
        verdicts = row["paradox"]["verdicts"]
        # Only the first pair on each backend runs the missing-observation control.
        if index == 0:
            require(verdicts["partial"]["verdict"] == "inconclusive", "Missing inconclusive control")
        for variant, effects, outcome in (("naive", 2, "violated"), ("idempotent", 1, "satisfied")):
            observed = row["ackcident"][variant]
            require(observed["database"] == {"deliveries": 1, "attempts": 2, "effects": effects,
                                             "acknowledgements": 1}
                    and observed["status"]["state"] == "completed"
                    and observed["status"]["history_id"] == verdicts[variant]["history_id"]
                    and verdicts[variant]["verdict"] == outcome, "Integration counts or verdict mismatch")


def integration(bundle, suite, manifest, hosted):
    names = by_name(bundle.evidence(suite["integration"]) + bundle.evidence(suite["compatibility"]))
    local = bundle.load(names.pop("m4-manifest.json"))
    require(set(names) == {"m4-acceptance.json", "m4-compatibility.json", "m4-regression.json"}
            and local["evidence_sha256"] == {key: bundle.files[path] for key, path in names.items()},
            "Integration report digest mismatch")
    differences = compare_builds(manifest, local["candidate"], hosted["candidate"])
    acceptance = bundle.load(names["m4-acceptance.json"])
    compatibility = bundle.load(names["m4-compatibility.json"])
    require(local["beta"] == hosted["beta"] == compatibility["sources"]["beta"]
            and compatibility["sources"]["candidate"] == suite["commit"]
            and compatibility["contracts"]["candidate"] == local["candidate"]["contracts"]
            and acceptance["build"] == local["candidate"]
            and acceptance["regression_sha256"] == local["evidence_sha256"]["m4-regression.json"],
            "Integration report identity mismatch")
    check_acceptance(acceptance)
    check_pairs(compatibility["pairs"], manifest)
    sizes = {"rabbitmq_trials": 60, "otp_trials": 2, "compatibility_cases": 30}
    for report in (local, hosted):
        require(report["protocol_versions"] == list(PROFILES)
                and all(report[key] == value for key, value in sizes.items()), "Wrong integration profile")
    return {**sizes, "hosted_binary_differences": differences}
