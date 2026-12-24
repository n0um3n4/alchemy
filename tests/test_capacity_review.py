"""Counterexamples for offline reference calculations. No running products required."""
from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    import review_capacity as review


def runner():
    return {"reference_runner": True, "smoke": False, "passed": True,
            "runner": {"cpu_affinity": [0, 1, 2, 3],
                       "cgroup_limits_bytes": {"memory.max": 8 * 1024**3, "memory.swap.max": 0}}}


class CapacityTests(unittest.TestCase):
    def test_quantiles_keep_every_observation(self):
        self.assertEqual(review.quantiles(reversed(range(100))), {"p50": 49, "p95": 94, "p99": 98})
        for values in ([], [1, -1], [False], [float("nan")], [float("inf")]):
            with self.assertRaises(ValueError):
                review.quantiles(values)

    def test_trace_citations_and_labels_match_the_generated_fixture(self):
        case = next(iter(review.corpus()))
        refs = [{"source_id": case["source"], "seq": n} for n in (1, 4)]
        row = {"rule": case["rule"], "label": case["label"], "source": case["source"],
               "fixture_sha256": sha256(review.encode(case["fixture"])).hexdigest(),
               "observation": {"findings": [{"rule": case["rule"], "evidence": refs}], "gaps": []},
               "predicted": "positive", "evidence_total": 2, "evidence_resolved": 2}
        review.check_case(row, case)
        for change in ({"label": "negative"}, {"predicted": "ambiguous"}, {"fixture_sha256": "old"},
                       {"evidence_resolved": 1}):
            with self.assertRaises(ValueError):
                review.check_case(row | change, case)
        refs[0]["seq"] = 999
        with self.assertRaises(ValueError):
            review.check_case(row, case)

    def test_page_order_can_change_but_coverage_and_limits_cannot(self):
        size = 256 * 1024**2
        summary = {"source_sha256": "data", "input_bytes": size, "indexed_records": 200_000, "services": [
            {"records": 20_000, "service_alias": f"application_{i:02d}"} for i in range(10)]}
        cold = {"elapsed_seconds": 60, "peak_rss_kib": 200, "peak_index_bytes": 100, "summary": summary}
        refusal = {"input_bytes": 2 * size + 1, "staging_removed": True, "code": "invalid_input"}
        queries = [{"reader": n % 8, "ordinal": n * 12_031 % 199_960, "elapsed_ms": 249}
                   for n in reversed(range(12_000))]
        report = runner() | {"source_bytes": size, "source_sha256": "data", "records": 200_000,
                             "trial_count": 3, "cold": [cold] * 3, "reader_p95_ms": 249, "queries": queries,
                             "readers": {"requests": 12_000, "peak_rss_kib": 200},
                             "oversized": refusal, "unregistered": refusal, "deep_frame": refusal}
        self.assertEqual(review.blackbox(report)["queries"], 12_000)
        for change in ({"cold": [cold, cold, cold | {"elapsed_seconds": 61}]},
                       {"oversized": refusal | {"staging_removed": False}},
                       {"queries": queries[1:] + [queries[1]]}):
            with self.assertRaises(ValueError):
                review.blackbox(report | change)
        for row in queries[:601]:
            row["elapsed_ms"] = 250
        with self.assertRaisesRegex(ValueError, "latency"):
            review.blackbox(report | {"reader_p95_ms": 250})


class EntropyTests(unittest.TestCase):
    def test_scale_thresholds_apply_to_distinct_queries(self):
        cold = [{"elapsed_ms": 15_000, "peak_rss_kib": 1024**2} for _ in range(30)]
        warm = [{"diff_id": f"edit{i % 2}", "report_id": f"r{i}", "elapsed_ms": 250, "affected_nodes": 98}
                for i in range(100)]
        report = runner() | {"fixture_sha256": review.FIXTURE_SHA256, "fixture_bytes": 50 * 1024**2,
                             "fixture_shape": {"files": 5000, "modules": 10000, "edges": 40000},
                             "warmup_requests": 4, "cold_trials": cold, "warm_queries": warm,
                             "cold_peak_rss_kib": 1024**2, "cold_p95_ms": 15_000, "warm_p95_ms": 250}
        review.entropy(report)
        for change in ({"cold_trials": cold[:-1]}, {"warm_queries": warm[:-1] + [warm[1]]},
                       {"cold_p95_ms": 14_999}, {"fixture_sha256": "stale"}):
            with self.assertRaises(ValueError):
                review.entropy(report | change)
        for row in warm[:6]:
            row["elapsed_ms"] = 251
        with self.assertRaises(ValueError):
            review.entropy(report | {"warm_p95_ms": 251})

    def test_wave_admission_publication_and_cancellation(self):
        waves = [{"diff_id": name, "report_id": name, "latency_ms": [1] * 4, "peak_rss_kib": 123}
                 for name in ("edit0", "edit1", "rust_edit")]
        report = {"passed": True, "fixture_sha256": review.FIXTURE_SHA256, "elapsed_seconds": 3600,
                  "target_seconds": 3600, "admission": {"accepted": 4, "refused_busy": 8, "excess_queued": 0},
                  "cancellation": {"cancel_delay_ms": 2000, "callback_poll": 80}, "waves": waves,
                  "sealed_reports": 5, "published_after_stop": 0, "peak_rss_kib": 123}
        review.entropy_soak(report)
        for change in ({"admission": report["admission"] | {"excess_queued": 1}},
                       {"cancellation": report["cancellation"] | {"cancel_delay_ms": 2001}},
                       {"published_after_stop": 1}, {"sealed_reports": 4}, {"elapsed_seconds": 3599}):
            with self.assertRaises(ValueError):
                review.entropy_soak(report | change)
        waves[-1]["latency_ms"].pop()
        with self.assertRaises(ValueError):
            review.entropy_soak(report)


class ParadoxTests(unittest.TestCase):
    def test_relabeling_a_budget_exit_does_not_pass(self):
        rows = []
        for i in range(200):
            label, reason = ("satisfied", "legal_order") if i % 2 else ("inconclusive", "budget_exhausted")
            rows.append({"history_id": f"history_overlap_{i}", "expected": [label, reason],
                         "model": "register_v1", "durable": True, "correct": True, "elapsed_ms": 5,
                         "expanded_states": 24 if i % 2 else 100000, "scratch_bytes": 4096,
                         "history_sha256": "a" * 64, "artifact_sha256": "b" * 64,
                         "observed": {"verdict_id": f"v{i}", "verdict": label, "reason": reason,
                                      "model": "register_v1"}})
        group = {"samples": rows, "target_percentile": 99, "target_ms": 2500, "incorrect": 0,
                 "verdicts": {"satisfied": 100, "inconclusive": 100}, "passed": True,
                 "latency_ms": {"p50": 5, "p95": 5, "p99": 5}}
        self.assertTrue(review.verdicts("overlap", group, set())[2])
        for row in rows[:3]:
            row["elapsed_ms"] = 2500
        with self.assertRaisesRegex(ValueError, "summary"):
            review.verdicts("overlap", group, set())
        group["latency_ms"]["p99"] = 2500
        group["passed"] = False
        self.assertFalse(review.verdicts("overlap", group, set())[2])
        rows[0]["expected"] = ["satisfied", "legal_order"]
        rows[0]["observed"].update(verdict="satisfied", reason="legal_order")
        with self.assertRaisesRegex(ValueError, "result"):
            review.verdicts("overlap", group, set())

    def test_cancellations_require_permit_release_and_zero_publications(self):
        data = {"samples_ms": [3] * 100, "latency_ms": {"p50": 3, "p95": 3, "p99": 3}, "passed": True,
                "concurrency": 4, "publications": review.publications(0), "active_permits_after_waves": 0}
        self.assertEqual(review.cancellations(data), 3)
        for change in ({"active_permits_after_waves": 1}, {"samples_ms": [3] * 99},
                       {"publications": review.publications(0) | {"verdicts": 1}}):
            with self.assertRaises(ValueError):
                review.cancellations(data | change)

    def test_only_the_retry_may_publish(self):
        part = {"calls": 20, "cancelled": 2, "uncancelled": 18, "stored_rows": review.publications(18),
                "seconds": 3600, "cancellation_drains": [{}], "verdicts": {"satisfied": 18}}
        restart = {"after_kill": review.publications(0), "after_retry": review.publications(1),
                   "retry": {"verdict": "violated", "reason": "duplicate_effect"}}
        report = {"target_seconds": 7200, "elapsed_seconds": 7200, "passed": True,
                  "segments": [part, part], "restart": restart}
        self.assertEqual(review.paradox_soak(report)["uncancelled"], 36)
        for change in ({"segments": [part]}, {"segments": [part, part | {"cancelled": 0}]},
                       {"restart": restart | {"after_kill": review.publications(1)}}):
            with self.assertRaises(ValueError):
                review.paradox_soak(report | change)


class EvidenceBindingTests(unittest.TestCase):
    def test_ticks_and_totals_are_independent_of_the_displayed_duration(self):
        original = {"minimum_seconds": 3600, "ticks_per_second": 100, "cpu_ticks": 360000,
                    "workload": "registered_diffs", "trials": 910, "failures": 0}
        recorded = {"workload": "registered_diffs", "cases": 910, "cpu_seconds": 3600.0, "failures": 0}
        self.assertEqual(review.cpu_workload(original, recorded), 910)
        for change in ({"cpu_ticks": 359999}, {"ticks_per_second": 0}, {"trials": 900}, {"failures": 1}):
            with self.assertRaises(ValueError):
                review.cpu_workload(original | change, recorded)

    def test_measurements_must_be_unique_and_match_the_frozen_executable(self):
        bundle = Mock()
        bundle.load.return_value = {"source_commit": "source", "build_sha256": "rebuild"}
        manifest = {"packages": {"blackbox": {"members": {"bin/blackbox": {"sha256": "candidate"}}}}}
        for files in (["bbx-3-capacity.json"], ["old/bbx-3-capacity.json", "new/bbx-3-capacity.json"]):
            with self.assertRaises(ValueError):
                review.performance(bundle, {"commit": "source"}, manifest, "blackbox", files)

    def test_two_core_comparison_cannot_replace_the_hosted_reference(self):
        results = [({"first": "a"}, []), ({"first": "b"}, [])]
        with patch.object(review, "campaign", side_effect=results):
            with self.assertRaises(ValueError):
                review.paradox({"passed": True}, {"passed": True})
        with patch.object(review, "campaign", return_value=results[0]):
            with self.assertRaises(ValueError):
                review.paradox({"passed": False}, {"passed": True})
