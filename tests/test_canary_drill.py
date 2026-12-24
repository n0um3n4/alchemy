"""The offline exercise routes only synthetic findings to in-memory role inboxes."""
import json
import unittest

from scripts import drill_canary


class DrillTest(unittest.TestCase):
    def test_all_abort_controls_and_no_delivery(self):
        report = drill_canary.replay()
        self.assertTrue(report["simulation"])
        self.assertEqual(report["cases"]["continuous"]["status"], "observed")
        self.assertEqual(report["cases"]["missed_check"]["status"], "incomplete")
        for control in ("failed_smokes", "product_threshold", "missing_telemetry", "queue_age"):
            self.assertEqual(report["cases"][control]["status"], "pause")
        for control in ("correctness_regression", "secret_exposure", "ownership_breach",
                        "evidence_mismatch", "destructive_effect", "stale_write", "leaked_resource"):
            self.assertEqual(report["cases"][control]["status"], "stop")
        self.assertEqual(report["escalation"]["recipients"], ["incident_lead", "recovery_owner"])
        self.assertIn("security_intake", report["cases"]["secret_exposure"]["route"])
        self.assertFalse(report["escalation"]["external_delivery"])
        self.assertEqual(json.dumps(drill_canary.replay()), json.dumps(report))

    def test_no_silent_fallback_for_a_missing_owner(self):
        result = drill_canary.replay()["cases"]["correctness_regression"]
        with self.assertRaisesRegex(ValueError, "unassigned"):
            drill_canary.exercise_escalation(result, {"incident_lead": []})
