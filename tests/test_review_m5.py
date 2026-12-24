"""Temporary evidence inventories and synthetic build identities for M5 review."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    from scripts import review_m5 as review


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "reports" / "ack.json"
        self.file.parent.mkdir()
        self.file.write_bytes(b'{"status":"verified"}')
        self.digest = review.checksum(self.file)
        self.line = f"{self.digest}  reports/ack.json\n"

    def pin(self, text):
        path = self.root / "SHA256SUMS"
        path.write_text(text)
        return review.checksum(path)

    def test_references_must_match_the_inventory(self):
        inventory = review.Inventory(self.root, self.pin(self.line))
        ref = {"path": "reports/ack.json", "sha256": self.digest}
        self.assertEqual(inventory.load(inventory.reference(ref))["status"], "verified")
        for change in ({"path": "../ack.json"}, {"sha256": "0" * 64}, {"path": "other.json"}):
            with self.assertRaises(ValueError):
                inventory.reference(ref | change)

    def test_changed_or_reindexed_copy_rejected(self):
        pin = self.pin(self.line)
        self.file.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            review.Inventory(self.root, pin)
        self.pin(f"{review.checksum(self.file)}  reports/ack.json\n")
        with self.assertRaises(ValueError):
            review.Inventory(self.root, pin)

    def test_links_extra_files_duplicate_entries_and_parent_traversal(self):
        for lines in (self.line * 2, f"{self.digest}  ../reports/ack.json\n"):
            with self.assertRaises(ValueError):
                review.Inventory(self.root, self.pin(lines))
        pin = self.pin(self.line)
        (self.root / "extra").touch()
        with self.assertRaises(ValueError):
            review.Inventory(self.root, pin)
        (self.root / "extra").unlink()
        self.file.parent.rename(self.root / "raw")
        self.file.parent.symlink_to(self.root / "raw")
        with self.assertRaises(ValueError):
            review.Inventory(self.root, pin)

    def test_ambiguous_metadata_rejected(self):
        self.file.write_bytes(b'{"status":"blocked","status":"verified"}')
        inventory = review.Inventory(self.root, self.pin(f"{review.checksum(self.file)}  reports/ack.json\n"))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            inventory.load("reports/ack.json")

    def test_missing_and_repeated_evidence_rejected(self):
        inventory = review.Inventory(self.root, self.pin(self.line))
        ref = {"path": "reports/ack.json", "sha256": self.digest}
        for evidence in ([], [ref, ref]):
            with self.assertRaises(ValueError):
                inventory.evidence({"evidence": evidence})
        self.file.unlink()
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            review.Inventory(self.root, inventory.pin)

    def test_workflow_and_source_are_checked_before_reading_subject(self):
        attestation = self.file.with_name("attestation.jsonl")
        attestation.write_bytes(b"synthetic")
        digest = review.checksum(attestation)
        inventory = review.Inventory(self.root, self.pin(self.line + f"{digest}  reports/attestation.jsonl\n"))
        name = "reports/ack.json"
        record = {"manifest": {"path": name, "sha256": self.digest},
                  "attestation": {"path": "reports/attestation.jsonl", "sha256": digest}}
        trust = Path("separate-root")
        with patch.object(review, "verify_subject", return_value={"passed": False}) as verify:
            with self.assertRaisesRegex(ValueError, "attestation"):
                review.signed_subject(inventory, trust, record, name, "a" * 64, review.PACKAGE_WORKFLOW)
            verify.assert_called_once_with(self.file, attestation, trust, review.PACKAGE_WORKFLOW, "a" * 64, 0)

    def test_rollback_needs_three_distinct_builds(self):
        for builds in ({"candidate": "c", "previous": "p"},
                       {"candidate": "c", "previous": "p", "earlier": "p"}):
            suite = {"package_sets": {role: {"commit": build * 64} for role, build in builds.items()}}
            with self.assertRaisesRegex(ValueError, "distinct"):
                review.package_sets(None, suite, None)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {"source_commit": "source", "packages": {
            product: {"members": {f"bin/{product}": {"sha256": product}}}
            for product in review.PRODUCT_FILES}}
        self.manifest["packages"]["ackcident"]["members"]["libexec/ackcident_lab"] = {"sha256": "worker"}

    def test_hosted_comparison_cannot_replace_the_packaged_build(self):
        digests = {product: product for product in review.PRODUCT_FILES} | {"ack_worker": "worker"}
        exact = {"commit": "source", "binaries": digests, "contracts": "same", "acceptance_script": "same"}
        other = exact | {"binaries": digests | {"ack_worker": "rebuild"}}
        self.assertEqual(review.compare_builds(self.manifest, exact, other), ["ack_worker"])
        with self.assertRaises(ValueError):
            review.compare_builds(self.manifest, other, exact)
        with self.assertRaises(ValueError):
            review.compare_builds(self.manifest, exact, other | {"contracts": "changed"})

    def test_matrix_needs_unique_pairs_and_installed_candidate_bytes(self):
        matrix = [{"protocol_version": version, "product": product, "client": client, "server": server,
                   "exit_code": 0, "installed_sha256": review.executable_digests(package)}
                  for product, package in self.manifest["packages"].items()
                  for version in review.PROFILES for client in ("candidate", "beta")
                  for server in ("candidate", "beta") if client != server or client == "candidate"]
        review.check_pairs(matrix, self.manifest)
        for rows in (matrix[:-1], matrix[1:] + [matrix[-1]], [matrix[0] | {"installed_sha256": {}}] + matrix[1:]):
            with self.assertRaises(ValueError):
                review.check_pairs(rows, self.manifest)

    def test_partial_outcome_and_database_counts_are_checked(self):
        def trial(n):
            backend, index = ("otp", 0) if n == 30 else ("rabbitmq", n)
            observations = {}
            outcomes = {"partial": {"verdict": "inconclusive"}} if index == 0 else {}
            for variant, count, verdict in (("naive", 2, "violated"), ("idempotent", 1, "satisfied")):
                observations[variant] = {
                    "database": {"deliveries": 1, "attempts": 2, "effects": count, "acknowledgements": 1},
                    "status": {"state": "completed", "history_id": variant}}
                outcomes[variant] = {"verdict": verdict, "history_id": variant}
            return {"backend": backend, "protocol": review.PROFILES[1 - index % 2],
                    "scope": f"{backend}_{index}", "seed": 7 + index,
                    "ackcident": observations, "paradox": {"verdicts": outcomes}}

        data = {"trial_pairs": 30, "trials": [trial(n) for n in range(30)], "otp_control": trial(30)}
        review.check_acceptance(data)
        data["otp_control"]["paradox"]["verdicts"]["partial"]["verdict"] = "satisfied"
        with self.assertRaises(ValueError):
            review.check_acceptance(data)
        data["otp_control"] = trial(30)
        data["trials"][10]["ackcident"]["naive"]["database"]["effects"] = 1
        with self.assertRaises(ValueError):
            review.check_acceptance(data)


class HandoffTests(unittest.TestCase):
    def test_missing_profile_and_wrong_supplement_fail(self):
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            review.installs(None, {"installs": [], "scope_pairs": 0}, {})
        other = Mock(spec=review.Inventory)
        other.load.return_value = {"candidate_commit": "another"}
        with self.assertRaisesRegex(ValueError, "Unrelated"):
            review.handoff(None, other, {"commit": "candidate"}, {})

    def test_synapse_requires_the_same_terminal_run_and_both_scopes(self):
        denial = {"tool": "synapse_status", "rejected_references": 2,
                  "matched_error": {"code": "unavailable_reference", "retry": "resolve_reference"}}
        report = {"tool": "synapse_submit", "result": {"state": "queued", "run_id": "one"},
                  "terminal": {"state": "succeeded", "attempt_count": 4, "run_id": "one"},
                  "authority": {"workspace": denial, "actor": denial}}
        self.assertEqual(review.check_install("synapse", report), 2)
        for change in ({"terminal": report["terminal"] | {"run_id": "another"}},
                       {"authority": {"workspace": denial}},
                       {"authority": report["authority"] | {"actor": denial | {"rejected_references": 1}}}):
            with self.assertRaises(ValueError):
                review.check_install("synapse", report | change)

    def test_scan_requires_the_recorded_advisories_and_matching_package_scope(self):
        package = "pkg:hex/example@1.0"
        packages = {package: {"ackcident": "a", "synapse": "b"}}
        suite = {"commit": "source", "build_sha256": "digest"}
        scan = {"source_commit": "source", "manifest_sha256": "digest", "database": review.OSV,
                "scan_completed": True, "component_count": 1, "queried_purls": [package],
                "public_advisories": {package: [{"id": "example-01"}]}}
        scope = scan | {"matched_packages": packages}
        result = review.advisory_scope(scan, scope, packages, suite)
        self.assertEqual(result["recorded_advisories"][0]["affected"], ["ackcident", "synapse"])
        for change in ({"scan_completed": False}, {"queried_purls": []}, {"manifest_sha256": "old"},
                       {"matched_packages": {package: {"ackcident": "a"}}},
                       {"matched_packages": {}, "public_advisories": {}}):
            with self.assertRaises(ValueError):
                review.advisory_scope(scan, scope | change, packages, suite)
