"""Controls for the offline SYN-3.2 reviewer. No live workers are required."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts/synapse_reference"), *sys.path]):
    from scripts.synapse_reference import review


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
