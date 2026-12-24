"""Synthetic negative controls. All approval records here are ephemeral test doubles."""
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import demo, plan


class ContractTest(unittest.TestCase):
    def test_demo_rejects_marked_diagnostic_on_success(self):
        result = CompletedProcess(["fixture"], 0, stdout=b"{}", stderr=demo.SENTINEL + b"\n")
        with patch.object(demo.subprocess, "run", return_value=result) as process:
            with self.assertRaisesRegex(ValueError, "Secret-shaped value in fixture stderr"):
                demo.invoke(["fixture"], demo.ROOT, {})
        self.assertTrue(process.call_args.kwargs["capture_output"])

    def test_goldens_and_provenance(self):
        entries, inventory = demo.read_corpus()
        self.assertEqual(len(entries), 12)
        self.assertEqual(
            {row["file"]: row["sha256"] for row in inventory},
            {fixture.name: sha256(fixture.read_bytes()).hexdigest() for fixture in demo.FIXTURES.glob("*.json")},
        )
        demo.validate(entries)

    def test_unlisted_fixture_is_rejected_before_decoding(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / "origins.toml").write_text(
                '[[source]]\nfiles = ["registered.json"]\norigin = "Synthetic test"\n',
                encoding="utf8",
            )
            (directory / "registered.json").write_text('{"artifact_id": "registered"}', encoding="utf8")
            (directory / "unlisted.json").write_text("invalid JSON", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Fixture origins must account for every JSON artifact"):
                demo.read_corpus(directory)

    def test_wrong_producer_and_unexpected_field(self):
        data = demo.fixtures()
        validator = demo.validate(data)
        item = deepcopy(data["art_history"])
        item["producer"] = "paradox"
        self.assertFalse(validator.is_valid(item))
        item = deepcopy(data["art_source"])
        item["payload"]["events"][0]["body"] = "synthetic_sentinel"
        self.assertFalse(validator.is_valid(item))

    def test_cross_run_or_dangling_reference(self):
        for field, value in [("run_id", "other"), ("artifact_id", "missing")]:
            data = demo.fixtures()
            data["art_source"][field] = value
            with self.assertRaises(ValueError):
                demo.validate(data)

    def test_unsafe_path_is_invalid(self):
        data = demo.fixtures()
        validator = demo.validate(data)
        for path in ("/etc/hosts", "../file", "app/../../file"):
            item = deepcopy(data["diff-1"])
            item["payload"]["files"] = [path]
            self.assertFalse(validator.is_valid(item))

    def test_diff_requires_normalized_unique_paths(self):
        data = demo.fixtures()
        validator = demo.validate(data)
        for paths in (
            ["lib//inventory/store.ex"],
            ["lib/inventory/store.ex/"],
            ["lib/inventory/store.ex\n"],
            ["lib/inventory/store.ex", "lib/inventory/store.ex"],
        ):
            with self.subTest(paths=paths):
                item = deepcopy(data["diff-1"])
                item["payload"]["files"] = paths
                self.assertFalse(validator.is_valid(item))

    def test_complete_impact_requires_zero_unresolved_edges(self):
        data = demo.fixtures()
        validator = demo.validate(data)
        item = data["art_impact"]
        item["payload"]["coverage"] = "complete"
        self.assertFalse(validator.is_valid(item))
        item["payload"]["unresolved_edges"] = 0
        self.assertTrue(validator.is_valid(item))
        item["payload"]["coverage"] = "partial"
        self.assertTrue(validator.is_valid(item))

    def test_impact_affected_modules_exclude_changed_modules(self):
        entries = demo.fixtures()
        impact = entries["art_impact"]["payload"]
        impact["affected"].extend(impact["changed"])
        with self.assertRaisesRegex(ValueError, "affected modules include changed modules"):
            demo.validate(entries)

    def test_each_agent_run_requires_matching_output_and_source(self):
        entries = demo.fixtures()
        extra = deepcopy(entries["art_agent"])
        extra["artifact_id"] = "art_agent_extra"
        entries[extra["artifact_id"]] = extra
        demo.validate(entries)

        for inputs, output, error in (
            (["art_source", "art_report"], "art_source", "wrong agent output"),
            (["art_agent_extra", "art_report"], "art_report", "agent run references itself"),
            (["diff-1", "art_report"], "art_report", "wrong agent parent kind"),
            (["art_source", "art_report_fixed"], "art_report_fixed", "wrong agent report source"),
        ):
            with self.subTest(inputs=inputs, output=output):
                extra["input_ids"] = inputs
                extra["payload"]["output_id"] = output
                with self.assertRaisesRegex(ValueError, error):
                    demo.validate(entries)

    def test_duplicate_commit_rejects_worker_crash_as_evidence(self):
        entries = demo.fixtures()
        # Sequence 2 exists in art_source but records the crash, not a commit.
        entries["art_report"]["payload"]["findings"][0]["evidence"][1]["seq"] = 2
        with self.assertRaisesRegex(ValueError, "bad duplicate commit evidence"):
            demo.validate(entries)

    def test_duplicate_commit_rejects_reversed_evidence(self):
        entries = demo.fixtures()
        entries["art_report"]["payload"]["findings"][0]["evidence"].reverse()
        with self.assertRaisesRegex(ValueError, "bad duplicate commit evidence"):
            demo.validate(entries)

    def test_duplicate_commit_requires_two_distinct_references_in_schema(self):
        entries = demo.fixtures()
        validator = demo.validate(entries)
        evidence = entries["art_report"]["payload"]["findings"][0]["evidence"]
        evidence[1] = deepcopy(evidence[0])
        self.assertFalse(validator.is_valid(entries["art_report"]))

    def test_report_gaps_must_match_the_trace(self):
        entries = demo.fixtures()
        del entries["art_source"]["payload"]["events"][1]
        report = entries["art_report"]["payload"]
        report["gaps"] = [{"from": 2, "to": 2}]
        demo.validate(entries)

        for gaps in ([], [{"from": 2, "to": 3}]):
            with self.subTest(gaps=gaps):
                report["gaps"] = gaps
                with self.assertRaisesRegex(ValueError, "report gaps do not match trace"):
                    demo.validate(entries)

    def test_trace_sequences_must_increase_in_recorded_order(self):
        entries = demo.fixtures()
        events = entries["art_source"]["payload"]["events"]
        events[1], events[2] = events[2], events[1]
        with self.assertRaisesRegex(ValueError, "trace sequences must increase"):
            demo.validate(entries)

    def test_unknown_outcome_requires_null(self):
        data = demo.fixtures()
        validator = demo.validate(data)
        op = data["art_history"]["payload"]["operations"][1]
        op["outcome"] = "unknown"
        self.assertFalse(validator.is_valid(data["art_history"]))
        op["result"] = None
        self.assertTrue(validator.is_valid(data["art_history"]))

    def test_verdict_requires_consistent_reason_and_witnesses(self):
        data = demo.fixtures()
        validator = demo.validate(data)
        for change in (
            {"verdict": "satisfied"},
            {"reason": "no_duplicate"},
            {"witness_op_ids": ["op_1"]},
            {"witness_op_ids": ["op_1", "op_1"]},
            {"verdict": "inconclusive", "reason": "budget_exhausted"},
        ):
            with self.subTest(change=change):
                item = deepcopy(data["art_verdict"])
                item["payload"].update(change)
                self.assertFalse(validator.is_valid(item))


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.stories = [replace(s, status="done") for s in plan.collect()]
        packages = {x: sha256(x.encode()).hexdigest() for x in plan.PRODUCTS.values()}
        for component in [*packages, "suite"]:
            entry = {"component": component, "status": "approved", "owner": "test-owner",
                     "reviewer": "test-reviewer", "commit": "b"*40,
                     "build_sha256": packages.get(component, "c"*64),
                     "approved_utc": "2020-01-01T00:00:00Z", "checks": {}}
            if component == "suite":
                entry["packages"] = packages
            for gate in plan.GLOBAL if component == "suite" else plan.CHECKS:
                p = self.directory / f"{component}-{gate}.txt"
                p.write_text("Only a fixture for " + gate)
                entry["checks"][gate] = {"result":"pass", "report": p.name,
                                         "sha256":sha256(p.read_bytes()).hexdigest()}
            (self.directory / f"{component}.json").write_text(json.dumps(entry))

    def verify(self):
        with redirect_stdout(StringIO()):
            plan.release(self.stories, self.directory)

    def test_consistent_inventory(self):
        self.verify()

    def test_open_story_blocks(self):
        self.stories[0] = replace(self.stories[0], status="open")
        with self.assertRaisesRegex(ValueError, "stories open"):
            self.verify()

    def test_missing_manifest_blocks(self):
        (self.directory / "paradox.json").unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            self.verify()

    def test_preflight_reports_concurrent_blockers_without_echoing_inputs(self):
        self.stories[0] = replace(self.stories[0], status="open")
        (self.directory / "paradox.json").unlink()
        (self.directory / "blackbox-security.txt").write_text("changed")
        path = self.directory / "synapse.json"
        obj = json.loads(path.read_text())
        obj["approved_utc"] = "private-value"
        path.write_text(json.dumps(obj))
        with self.assertRaises(ValueError) as failure:
            self.verify()
        message = str(failure.exception)
        for reason in (self.stories[0].story_id, "paradox", "blackbox", "hash mismatch", "synapse"):
            self.assertIn(reason, message)
        self.assertNotIn("private-value", message)

    def test_ambiguous_nested_result_blocks(self):
        path = self.directory / "suite.json"
        path.write_text(path.read_text().replace('"result": "pass"', '"result":"fail","result":"pass"', 1))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.verify()

    def test_only_direct_relative_report_paths_are_allowed(self):
        path = self.directory / "suite.json"
        obj = json.loads(path.read_text())
        entry = obj["checks"]["support"]
        nested = self.directory / "reports"
        nested.mkdir()
        report = nested / entry["report"]
        (self.directory / report.name).rename(report)
        (self.directory / "alias").symlink_to(nested, target_is_directory=True)
        for reference in (str(report), f"alias/{report.name}", f"reports/../reports/{report.name}"):
            entry["report"] = reference
            path.write_text(json.dumps(obj))
            with self.subTest(reference=reference), self.assertRaisesRegex(ValueError, "invalid report"):
                self.verify()
        entry["report"] = f"reports/{report.name}"
        path.write_text(json.dumps(obj))
        self.verify()

    def test_changed_report_blocks(self):
        (self.directory / "synapse-security.txt").write_text("changed")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            self.verify()

    def test_mismatched_package_blocks(self):
        p = self.directory / "suite.json"
        obj = json.loads(p.read_text())
        obj["packages"]["entropy"] = "0" * 64
        p.write_text(json.dumps(obj))
        with self.assertRaisesRegex(ValueError, "wrong package"):
            self.verify()

    def test_review_conflict_blocks(self):
        p = self.directory / "blackbox.json"
        obj = json.loads(p.read_text())
        obj["reviewer"] = obj["owner"]
        p.write_text(json.dumps(obj))
        with self.assertRaisesRegex(ValueError, "independent approval"):
            self.verify()


class PlanningTest(unittest.TestCase):
    def test_beta_can_start_before_siblings(self):
        stories = [replace(s, status="done" if s.milestone in {"M0", "M1", "ACK-1"} else "open")
                   for s in plan.collect()]
        ready = {s.milestone for s in plan.actionable(stories)}
        self.assertIn("ACK-2", ready)
        self.assertIn("PAR-1", ready)
        self.assertNotIn("M2", ready)
        self.assertNotIn("ACK-3", ready)

    def test_deleted_story_or_cycle_blocks(self):
        items = plan.collect()
        graph = json.loads((plan.ROOT / "planning/milestones.json").read_text())
        with self.assertRaises(ValueError):
            plan.validate_graph(graph, items[1:])
        graph["M0"]["after"] = ["M6"]
        with self.assertRaises(ValueError):
            plan.validate_graph(graph, items)
