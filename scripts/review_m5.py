"""Replay recorded M5 evidence offline. This tool never issues an approval."""
import argparse
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile

from check_candidate_advisories import OSV, packages_by_component
from check_candidate_provenance import INTEGRATION_WORKFLOW, PACKAGE_WORKFLOW, verify_subject
from demo import checked_json
from package_candidates import MANIFEST, PRODUCT_FILES, REVISION, checksum, encoded, require, verify
from plan import CHECKS
from rehearse_installs import PROFILES, executable_digests, validate_install
from review_ack import capacity, soak
from review_capacity import performance
from review_withdrawal import withdrawal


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


def check_install(product, report):
    tool, expected = {
        "ackcident": ("ackcident_run", {"state": "admitted"}),
        "synapse": ("synapse_submit", {"state": "queued"}),
        "blackbox": ("blackbox_investigate", {"finding_count": 1}),
        "entropy": ("entropy_impact", {"coverage": "complete", "unresolved_edges": 0}),
        "paradox": ("paradox_check", {"verdict": "violated"}),
    }[product]
    require(report["tool"] == tool and all(report["result"][k] == v for k, v in expected.items()),
            "Missing or unexpected installation result")
    if product in ("ackcident", "synapse"):
        terminal = report["terminal"]
        state, attempts = ("completed", 1) if product == "ackcident" else ("succeeded", 4)
        require(terminal["run_id"] == report["result"]["run_id"] and terminal["state"] == state
                and terminal["attempt_count"] == attempts, "Unfinished installation run")
        tool = f"{product}_status"
    scopes = ("workspace", "actor") if product == "synapse" else ("workspace",)
    denied = {"tool": tool, "rejected_references": 2,
              "matched_error": {"code": "unavailable_reference", "retry": "resolve_reference"}}
    require(report["authority"] == {scope: denied for scope in scopes}, "Incomplete reference denial check")
    return len(scopes)


def installs(supplement, index, manifest):
    required = {(product, version) for product in PRODUCT_FILES for version in PROFILES}
    pairs = 0
    for item in index["installs"]:
        product, version = item["product"], item["version"]
        require((product, version) in required, "Unexpected or repeated installation")
        required.remove((product, version))
        package = manifest["packages"][product]
        require(item["package"] == package["sha256"], "Installation index has a different package")
        ref = {"path": item["report"], "sha256": item["sha256"]}
        name = supplement.reference(ref, f"{version}/{product}.json")
        report = validate_install((supplement.root / name).read_bytes(), product, version, package)
        pairs += check_install(product, report)
    require(not required and pairs == index["scope_pairs"], "Incomplete package or scope coverage")
    return {"installs": len(index["installs"]), "scope_pairs": pairs}


def advisory_scope(scan, scope, packages, suite):
    # The archived scans ran minutes apart. Both must cover the packaged SBOMs.
    for record in (scan, scope):
        require(record["source_commit"] == suite["commit"] and record["manifest_sha256"] == suite["build_sha256"]
                and record["database"] == OSV and record["scan_completed"] is True
                and record["component_count"] == len(packages) and record["queried_purls"] == sorted(packages),
                "Incomplete advisory scan or wrong package set")
    advisories = scope["public_advisories"]
    require(advisories == scan["public_advisories"] and advisories.keys() <= packages.keys()
            and scope["matched_packages"] == {purl: packages[purl] for purl in advisories},
            "Advisory results disagree with the inventory")
    findings = []
    for purl, rows in sorted(advisories.items()):
        require(rows and all(re.fullmatch("[A-Za-z0-9_-]{1,100}", row["id"]) for row in rows),
                "Invalid advisory identifier")
        findings.append({"component": purl, "affected": sorted(packages[purl]),
                         "ids": sorted(row["id"] for row in rows)})
    return {"components": len(packages), "recorded_advisories": findings}


def handoff(bundle, supplement, suite, manifest):
    index = supplement.load("index.json")
    require(index["candidate_commit"] == suite["commit"] and index["manifest_sha256"] == suite["build_sha256"]
            and index["inventory_sha256"] == bundle.pin
            and index["provenance_sha256"] == supplement.files["offline.json"], "Unrelated handoff supplement")
    proof = supplement.load("offline.json")
    require(proof["source_commit"] == suite["commit"] and proof["passed"] is True
            and set(proof["archives"]) == set(PRODUCT_FILES)
            and all(item["passed"] is True and item["verified_sha256"] == suite["packages"][name]
                    for name, item in proof["archives"].items()), "Wrong installation provenance")
    for key, record in (("candidate_manifest", suite["package_sets"]["candidate"]),
                        ("integration_manifest", suite["hosted_integration"])):
        check = proof["attestations"][key]
        require(check["passed"] is True and check["subject_sha256"] == record["manifest"]["sha256"]
                and check["bundle_sha256"] == record["attestation"]["sha256"], "Different handoff attestation")
    packages = packages_by_component(bundle.root / "packages/candidate", manifest)
    return {**installs(supplement, index, manifest),
            **advisory_scope(supplement.load("candidate-advisories.json"),
                             supplement.load("advisory-scope.json"), packages, suite)}


def ackcident(bundle, evidence, images):
    workload = by_name(evidence["performance"])
    recovery = by_name(evidence["recovery"])
    first = recovery["ack-3-canary.json"]
    excluded = images["earlier"]["source_commit"][:7]
    return {
        "packages": images,
        "workload": capacity(bundle.load(workload["ack-3-workload.json"]), images["candidate"]),
        "soak": soak(bundle.load(workload["ack-3-soak.json"]), images["candidate"]),
        "withdrawal": withdrawal(
            images, bundle.load(first), bundle.files[first], bundle.load(recovery["ack-rollback.json"]),
            bundle.load(recovery[f"ack-rollback-to-{excluded}.json"]),
            bundle.load(recovery["ack-keys-downgrade.json"]), bundle.load(recovery["ack-keys-upgrade.json"])),
    }


def trial_results(summary, digests):
    # Trial filenames change when moving a bundle. Compare the results by digest.
    records = {row["sha256"]: {k: v for k, v in row.items() if k != "file"} for row in summary["trials"]}
    require(len(records) == len(summary["trials"]) == len(digests) and set(records) == set(digests),
            "Missing, repeated or unrelated Synapse trial")
    require(all(row["status"] in {"incomplete", "passed", "network_limit_exceeded"} for row in records.values()),
            "Invalid Synapse trial")
    passing = sum(row["status"] == "passed" for row in records.values())
    require(summary["passing_trials"] == passing and summary["required_passing_trials"] == 3,
            "Incorrect Synapse trial count")
    return records


def synapse(bundle, evidence, state):
    paths = [name for name in evidence if re.fullmatch(r"reports/syn-3-reference-[^/]+/trial-[0-9]+/result.json", name)]
    digests = [bundle.files[name] for name in paths]
    require(digests, "Missing reference trials")
    reviews = by_name([name for name in evidence if not name.endswith("/result.json")])
    # The existing reviewer relies on assertions and has its own script imports.
    result = subprocess.run([
        sys.executable, "-E", "-B", Path(__file__).with_name("synapse_reference") / "review.py",
        bundle.root / "packages/candidate", *(bundle.root / name for name in paths),
    ], capture_output=True, timeout=180)
    replay = checked_json(result.stdout, "Synapse trial replay")
    trials = trial_results(replay, digests)
    # The first archived reviewer predates the timing and CPU fields. The
    # independence replay added timing, but only the current one emits CPU layout.
    for report, newer_fields in (("recomputed.json", {"cpu_layout", "loss_at_ms", "restart_after_ms"}),
                                 ("independence.json", {"cpu_layout"})):
        recorded = bundle.load(reviews[report])
        projected = {digest: {k: v for k, v in row.items() if k not in newer_fields}
                     for digest, row in trials.items()}
        require(projected == trial_results(recorded, digests)
                and all(replay[key] == recorded[key] for key in
                        ("source_commit", "manifest_sha256", "build_sha256", "schema_sha256")),
                "Synapse results differ from the archived review")
    blocked = replay["passing_trials"] < 3
    require(result.returncode == int(blocked) and state == ("blocked" if blocked else "verified"),
            "Synapse gate differs from trial results")
    return {"required_passing_trials": 3, "passing_trials": replay["passing_trials"],
            "trials": [{key: row[key] for key in ("sha256", "status", "peak_round_trip_ms") if key in row}
                       for row in sorted(trials.values(), key=lambda row: row["sha256"])]}


class ReplayError(ValueError):
    pass


@contextmanager
def checking(stage):
    try:
        yield
    except (AttributeError, IndexError, KeyError, OSError, OverflowError, RecursionError, TypeError,
            ValueError, subprocess.SubprocessError, tarfile.TarError):
        # Exceptions can contain report data. Only print the local stage name.
        raise ReplayError(f"M5 replay failed during {stage}.") from None


def review(args):
    trust = args.trusted_root
    with checking("inventory verification"):
        require(trust.is_file() and all(not trust.resolve().is_relative_to(path.resolve())
                                        for path in (args.bundle, args.supplement)), "Use a separate trust root")
        bundle = Inventory(args.bundle, args.inventory_sha256)
        supplement = Inventory(args.supplement, args.supplement_sha256)
        suite = bundle.load("suite.json")
        trust_digest = checksum(trust)
    with checking("package and workflow verification"):
        images = package_sets(bundle, suite, trust)
        manifest = bundle.load(f"packages/candidate/{MANIFEST}")
        require(sorted(manifest["mcp_versions"]) == list(PROFILES), "Wrong candidate protocol versions")
        hosted = signed_subject(bundle, trust, suite["hosted_integration"], "integration/m4-manifest.json",
                                suite["commit"], INTEGRATION_WORKFLOW)
        require(checksum(trust) == trust_digest, "Trust root changed")
    with checking("product evidence verification"):
        states, evidence = product_records(bundle, suite, manifest)
    with checking("integration replay"):
        integrated = integration(bundle, suite, manifest, hosted)
    with checking("installation and advisory checks"):
        supplemental = handoff(bundle, supplement, suite, manifest)
    with checking("ACKcident replay"):
        ack = ackcident(bundle, evidence["ackcident"], images)
    measurements = {}
    for product in ("blackbox", "entropy", "paradox"):
        with checking(f"{product} performance replay"):
            require(states[product]["performance"] == "verified", "Unexpected performance state")
            measurements[product] = performance(bundle, suite, manifest, product, evidence[product]["performance"])
    with checking("Synapse replay"):
        syn = synapse(bundle, evidence["synapse"]["performance"], states["synapse"]["performance"])
    return {
        "review_only": True, "independent_review_required": True, "draft_checks": states,
        "source_commit": suite["commit"], "manifest_sha256": suite["build_sha256"],
        "suite_sha256": bundle.files["suite.json"], "inventory_sha256": bundle.pin,
        "supplement_sha256": supplement.pin, "trusted_root_sha256": trust_digest,
        "integration": integrated, "handoff": supplemental, "ackcident": ack, "synapse": syn, **measurements,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--inventory-sha256", required=True)
    parser.add_argument("--supplement", type=Path, required=True)
    parser.add_argument("--supplement-sha256", required=True)
    parser.add_argument("--trusted-root", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = review(args)
    except ReplayError as error:
        print(error, file=sys.stderr)
        return 2
    sys.stdout.buffer.write(encoded(report))
    return int(any("blocked" in checks.values() for checks in report["draft_checks"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
