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
