"""Boundary cases for the offline two-pool canary policy."""
from dataclasses import replace
import unittest

from scripts.canary import Observation, assess


FIRST = Observation("isolated", 0, "1" * 64, "2" * 64, "pass", True)
SECOND = replace(FIRST, pool="second", at=1)


def check(events, until=None, enabled=True):
    return assess(events, candidate=FIRST.candidate, recovery=FIRST.recovery,
                  as_of=events[-1].at if until is None else until, second_enabled=enabled)


def day():
    return [FIRST] + [replace(pool, at=t) for t in range(1, 86402, 300) for pool in (FIRST, SECOND)]


class CanaryTest(unittest.TestCase):
    def test_requires_24_hours_of_both_pools(self):
        events = day()
        self.assertEqual(check(events)["status"], "observed")
        self.assertEqual(check(events[:-1])["status"], "incomplete")
        self.assertEqual(check(events[:-2], 86401)["status"], "incomplete")
        self.assertEqual(check([FIRST], 1)["status"], "incomplete")
        self.assertEqual(check([], 0)["status"], "incomplete")
        self.assertEqual(check([], 600)["status"], "pause")

    def test_reject_ungranted_pool_and_wrong_order(self):
        for events in ([SECOND], [replace(FIRST, smoke="fail"), SECOND],
                       [FIRST, replace(SECOND, pool="other")]):
            self.assertEqual(check(events)["status"], "stop")
        self.assertEqual(check([FIRST, SECOND], enabled=False)["status"], "stop")

    def test_failed_smokes_do_not_cancel_across_pools(self):
        failure = replace(FIRST, smoke="fail", at=2)
        events = [FIRST, SECOND, failure, replace(SECOND, at=3)]
        self.assertEqual(check(events)["status"], "incomplete")
        events.extend([replace(failure, at=4), replace(FIRST, at=5)])
        self.assertEqual(check(events)["status"], "pause")
        events[3] = replace(FIRST, at=3)
        self.assertEqual(check(events)["status"], "incomplete")

    def test_lost_telemetry_and_missing_tail(self):
        self.assertEqual(check([FIRST, SECOND], 599)["status"], "incomplete")
        self.assertEqual(check([FIRST, SECOND], 600)["status"], "pause")
        events = [FIRST, SECOND, replace(SECOND, at=300), replace(FIRST, at=300, telemetry=False)]
        self.assertEqual(check(events + [replace(FIRST, at=600)])["status"], "pause")
        self.assertEqual(check(events + [replace(FIRST, at=599)])["status"], "incomplete")

    def test_coverage_gaps_survive_later_successes(self):
        events = day()
        events[3] = replace(FIRST, at=302)
        events[4] = replace(SECOND, at=302)
        self.assertEqual(check(events)["status"], "incomplete")
        events = day()
        events[3] = replace(events[3], smoke="unknown")
        self.assertEqual(check(events)["status"], "incomplete")
        self.assertEqual(check(day() + [replace(SECOND, at=86402, smoke="fail")])["status"], "incomplete")

    def test_stop_supersedes_pause_and_preserves_expected_recovery(self):
        events = [FIRST, SECOND, replace(FIRST, at=120, queue_high_seconds=119)]
        self.assertEqual(check(events)["status"], "incomplete")
        events.append(replace(FIRST, at=121, queue_high_seconds=120))
        self.assertEqual(check(events)["status"], "pause")
        for attr in ("candidate", "recovery"):
            result = check([*events, replace(SECOND, at=122, **{attr: "0" * 64}), replace(FIRST, at=123)])
            self.assertEqual(result["status"], "stop")
            self.assertEqual(result["recovery"], FIRST.recovery)
            self.assertEqual(result["findings"][-1]["reason"], "evidence_mismatch")

    def test_reject_ambiguous_samples(self):
        for events in ([FIRST, FIRST], [SECOND, FIRST], [replace(FIRST, smoke="ok")],
                       [replace(FIRST, at=False)], [replace(FIRST, telemetry="yes")],
                       [replace(FIRST, alerts=("unexpected",))], [replace(FIRST, queue_high_seconds=-1)]):
            with self.subTest(events=events), self.assertRaises(ValueError):
                check(events, until=10)
