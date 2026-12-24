"""Synthetic controls for replaying ACKcident qualification evidence."""
import unittest

from scripts import review_ack as review


IMAGE = {"source_commit": "a" * 64, "controller_sha256": "b" * 64, "worker_sha256": "c" * 64}


def case(index, seed, run):
    scenario, variant = review.CELLS[index]
    attempts = 2 if index in (2, 3, 4, 5) else 1
    return {"scenario": scenario, "variant": variant, "seed": seed, "key": f"case_{index}_{seed}",
            "attempt_count": attempts, "state": "completed", "run_id": run,
            "history_id": run + "_history", "trace_id": run + "_trace",
            "database_counts": [attempts, 1, 2 if index == 4 else 1], "matched": True, "elapsed_ms": 5}


def workload():
    runs, summaries = {}, {}
    for backend in ("otp", "rabbitmq"):
        samples = [case(index, seed, f"{backend}_{index}_{seed}") for index in range(8) for seed in range(125)]
        warmup = [dict(case(i, 0, f"{backend}_warm_{i}"), key=f"warm_{i}", elapsed_ms=60_000)
                  for i in range(4)]
        runs[backend] = {"cases": samples[::-1], "warmup": warmup, "discovery_ms": 5,
                         "controller_peak_rss_kib": 200, "maximum_observed_active": 4,
                         "active_after_eof": 0, "database_setup_ms": 100}
        summaries[backend] = {"recorded_trials": 1000, "completed_trials": 1000, "mismatches": 0,
                              "unmatched_database_runs": [], "maximum_ms": 5, "passed": True,
                              "latency_ms": {"p50": 5, "p95": 5, "p99": 5}}
    runs["rabbitmq"].update(remaining_broker_queues=0, broker_start_ms=10)
    return {"source_commit": IMAGE["source_commit"], "runs": runs, "summaries": summaries,
            "build_sha256": {"controller": IMAGE["controller_sha256"], "worker": IMAGE["worker_sha256"]},
            "concurrency": 4, "trials_per_cell": 125, "quantile_method": "nearest rank",
            "runner": {"cpu_affinity": [0, 1, 4, 7],
                       "cgroup_limits_bytes": {"memory.max": 8 * 1024**3, "memory.swap.max": 0}}}


class CapacityTests(unittest.TestCase):
    def test_nearest_rank_boundaries_and_cold_samples(self):
        report = workload()
        for index, row in enumerate(report["runs"]["otp"]["cases"]):
            row["elapsed_ms"] = 5000 if index < 950 else 10000 if index < 990 else 30000
        report["summaries"]["otp"].update(maximum_ms=30000, latency_ms={"p50": 5000, "p95": 5000, "p99": 10000})
        result = review.capacity(report, IMAGE)
        self.assertEqual(result["otp"]["latency_ms"]["p99"], 10000)
        self.assertEqual(result["rabbitmq"]["latency_ms"]["p95"], 5)
        # A matching reported summary cannot excuse a real threshold violation.
        report["runs"]["otp"]["cases"][949]["elapsed_ms"] = 10000
        report["summaries"]["otp"]["latency_ms"]["p95"] = 10000
        with self.assertRaisesRegex(ValueError, "latency"):
            review.capacity(report, IMAGE)

    def test_missing_or_changed_samples_block_even_with_passing_summary(self):
        for mutate in (
            lambda r: r["runs"]["otp"]["cases"].pop(),
            lambda r: r["runs"]["otp"]["cases"][0].update(seed=123, key="case_7_123"),
            lambda r: r["runs"]["otp"]["cases"][0].update(run_id="otp_7_123"),
            lambda r: r["runs"]["otp"]["cases"][0].update(elapsed_ms=True),
            lambda r: r["runs"]["otp"]["cases"][0].update(database_counts=[1, 1, 2]),
            lambda r: r["runs"]["otp"]["warmup"][0].update(database_counts=[1, 0, 1]),
            lambda r: r["runs"]["rabbitmq"].pop("remaining_broker_queues"),
            lambda r: r["runs"]["otp"].update(active_after_eof=1),
            lambda r: r["summaries"]["otp"].update(maximum_ms=6),
            lambda r: r["build_sha256"].update(worker="0" * 64),
            lambda r: r["runner"].update(cpu_affinity=[0, 0, 2, 3]),
        ):
            report = workload()
            mutate(report)
            with self.subTest(change=mutate.__code__.co_firstlineno), self.assertRaises(ValueError):
                review.capacity(report, IMAGE)
