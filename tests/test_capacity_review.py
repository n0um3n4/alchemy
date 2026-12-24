"""Counterexamples for offline reference calculations. No running products required."""
from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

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
