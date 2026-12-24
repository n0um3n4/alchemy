"""Controls for the offline SYN-3.2 reviewer. No live workers are required."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts/synapse_reference"), *sys.path]):
    from scripts.synapse_reference import review


class SubmissionReviewTest(unittest.TestCase):
    def setUp(self):
        self.workload = replace(review.REFERENCE, warmup=1, seconds=1)
        rate = review.capacity.RATE
        self.samples = [
            {"request_key": f"scheduler_{i:05d}", "warmup": i < rate,
             "submission_ms": 30, "send_delay_ms": 1.2, "run_id": f"run_{i}"}
            for i in range(2 * rate)
        ]
        self.busy = self.samples[-1]
        self.busy.pop("run_id")
        self.busy["error"] = {"code": "busy", "retry": "backoff", "correlation_id": "wait"}

    def test_responses_may_arrive_out_of_order(self):
        review.check_submissions(self.samples[::-1], self.workload)

    def test_swapped_phases_do_not_pass_by_total_count(self):
        self.samples[0]["warmup"], self.busy["warmup"] = False, True
        with self.assertRaises(ValueError):
            review.check_submissions(self.samples, self.workload)

    def test_outcome_and_timing_are_checked_before_aggregation(self):
        for change in [
            {"error": {"code": "rejected", "retry": "backoff", "correlation_id": "wait"}},
            {"run_id": "also_accepted"},
            {"submission_ms": -1},
            {"send_delay_ms": float("nan")},
            {"request_key": "scheduler_00000"},
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                review.check_submissions([*self.samples[:-1], self.busy | change], self.workload)

    def test_repeated_admission_or_refusal_is_invalid(self):
        for reply in (self.samples[0], self.busy):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                duplicate = reply | {"request_key": self.samples[1]["request_key"], "warmup": True}
                review.check_submissions([self.samples[0], duplicate, *self.samples[2:]], self.workload)


class TrialReviewTest(unittest.TestCase):
    def setUp(self):
        self.report = {
            "workload_started_at_ms": 1_000_000,
            "worker_nodes": dict.fromkeys(["a", "b", "c", "replacement"]),
            "ledger": [{"run_id": "first"}, {"run_id": "second"}],
            "outage": {
                "owner": "a",
                "stopped_at_ms": 1_720_177,
                "restart_requested_at_ms": 1_780_305,
                "restarted_at_ms": 1_792_701,
            },
        }

    def test_editing_start_time_does_not_create_an_independent_trial(self):
        seen = set()
        review.record_trial(self.report, seen)
        copy = deepcopy(self.report)
        copy["workload_started_at_ms"] += 1
        with self.assertRaisesRegex(ValueError, "reused"):
            review.record_trial(copy, seen)

    def test_partial_overlap_in_workers_or_runs_blocks_reuse(self):
        seen = set()
        review.record_trial(self.report, seen)
        trial = {
            "worker_nodes": dict.fromkeys(["d", "e", "f", "replacement"]),
            "ledger": [{"run_id": "third"}],
        }
        with self.assertRaisesRegex(ValueError, "reused"):
            review.record_trial(trial, seen)
        trial["worker_nodes"] = dict.fromkeys(["d", "e", "f", "g"])
        trial["ledger"].append({"run_id": "first"})
        with self.assertRaisesRegex(ValueError, "reused"):
            review.record_trial(trial, seen)
        trial["ledger"].pop()
        review.record_trial(trial, seen)

    def test_loss_excludes_warmup_and_restart_excludes_guest_boot(self):
        self.assertEqual(review.outage_timing(self.report),
                         {"loss_at_ms": 600_177, "restart_after_ms": 60_128})

    def test_inconsistent_node_loss_or_restart_is_rejected(self):
        for key, timestamp in [
            ("stopped_at_ms", 1_600_177),  # ten minutes from the start of warm-up
            ("restart_requested_at_ms", 1_720_305),  # just 128 ms offline
            ("restart_requested_at_ms", 1_840_305),
            ("restarted_at_ms", 1_780_000),  # before the restart request
            ("restarted_at_ms", 2_921_000),  # outside the measured window
        ]:
            with self.subTest(key=key, timestamp=timestamp):
                report = deepcopy(self.report)
                report["outage"][key] = timestamp
                with self.assertRaises(ValueError):
                    review.outage_timing(report)


class ReferenceResourceTest(unittest.TestCase):
    def setUp(self):
        self.cpus = list(range(4, 32, 2))
        self.report = {
            "runner": {"cpu_affinity": self.cpus, "host_memory_bytes": 32 * 1024**3,
                       "cgroup_limits_bytes": {"memory.max": 22 * 1024**3, "memory.swap.max": 0}},
            "workers": {"vcpus": 2, "ram_mib": 4096, "slots": 8,
                        "cpu_pairs": [self.cpus[2:4], self.cpus[4:6], self.cpus[6:8]]},
            "postgresql": {"vcpus": 4, "ram_mib": 8192, "cpus": self.cpus[8:12],
                           "ssd_bytes": 512 * 1024**2},
        }

    def test_noncontiguous_affinity_with_spare_cpus(self):
        layout = review.check_resources(self.report)
        self.assertEqual(layout["client"], [4, 6])
        self.assertEqual(layout["workers"], [[8, 10], [12, 14], [16, 18]])
        self.assertEqual(layout["postgresql"], [20, 22, 24, 26])

    def test_invalid_guest_placement_or_limits(self):
        for section, key, value in (
            ("runner", "cpu_affinity", self.cpus[:11]),
            ("runner", "cpu_affinity", self.cpus[:12] + [26]),
            ("workers", "cpu_pairs", [[8, 10], [10, 12], [16, 18]]),
            ("workers", "cpu_pairs", [[4, 6], [12, 14], [16, 18]]),
            ("workers", "cpu_pairs", [[8, 10], [12, 14], [16, 32]]),
            ("postgresql", "cpus", [18, 22, 24, 26]),
            ("postgresql", "ssd_bytes", 1024),
            ("runner", "host_memory_bytes", 8 * 1024**3),
            ("runner", "cgroup_limits_bytes", {"memory.max": 22 * 1024**3, "memory.swap.max": 1}),
        ):
            report = deepcopy(self.report)
            report[section][key] = value
            with self.subTest(section=section, key=key), self.assertRaises(ValueError):
                review.check_resources(report)

    def test_round_trips_and_rss_require_actual_measurements(self):
        report = {"worker_nodes": {name: {"ping_ms": [0.8] * 24, "peak_rss_kib": 1024}
                                   for name in ("a", "b", "c", "d")},
                  "outage": {"owner": "c"}}
        report["initial_network"] = {name: deepcopy(report["worker_nodes"][name]) for name in "abc"}
        self.assertEqual(review.network_peak(report), 0.8)
        changed = deepcopy(report)
        changed["initial_network"]["a"]["peak_rss_kib"] += 1
        with self.assertRaisesRegex(ValueError, "decreased"):
            review.network_peak(changed)
        for field, value in (("ping_ms", [True] * 24), ("ping_ms", [float("nan")] * 24),
                             ("peak_rss_kib", True), ("peak_rss_kib", 0.5)):
            edited = deepcopy(report)
            edited["worker_nodes"]["d"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                review.network_peak(edited)
