"""Replay controls use synthetic observations and never start a controller."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from tests.test_ack_review import audit, case, restart

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    from scripts import review_withdrawal as review


def frame(stream, message):
    text = json.dumps({"jsonrpc": "2.0", **message}) + "\n"
    return {"stream": stream, "bytes": len(text), "sha256": sha256(text.encode()).hexdigest(), "text": text}


def call(number, name, arguments, body):
    return [frame("stdin", {"id": number, "method": "tools/call",
                            "params": {"name": name, "arguments": arguments}}),
            frame("stdout", {"id": number, "result": {"isError": False, "structuredContent": body,
                                                      "content": [{"type": "text", "text": json.dumps(body)}]}})]


def canary():
    return [dict(case(cell, seed, f"{backend}_{cell}_{seed}"), backend=backend, group="canary",
                 key=f"canary_{backend}_case_{cell}_{seed}") for backend in ("otp", "rabbitmq")
            for cell, seed in [*((i, n) for i in range(8) for n in range(3)), (6, 3)]]


def handoff():
    original = canary()
    saved = original[-1]
    recovery = restart(3)
    smoke = dict(case(1, 0, "smoke"), request_key="rollback_one_slot", backend="otp", group="rollback_one_slot")
    interrupted = {key: recovery[key] for key in ("run_id", "backend", "phase", "expected_counts")}
    saved_call = lambda i: call(i, "ackcident_status", {"run_id": saved["run_id"]}, review.status(saved))
    admission = {"scenario": "no_fault", "variant": "naive", "seed": 3, "backend": "rabbitmq",
                 "request_key": "restart_3"}
    return {
        "cases": [*original, smoke], "canary_audit": audit(50), "restarts": [recovery], "withdrawn": interrupted,
        "preserved_artifacts": artifacts(original),
        "withdrawal_transcript": saved_call(13) + call(14, "ackcident_run", admission,
                                                       {"state": "admitted", "run_id": recovery["run_id"]}),
        "rollback_transcript": (
            call(4, "ackcident_status", {"run_id": recovery["run_id"]}, recovery["status"]) + saved_call(5)
            + call(6, "ackcident_run", review.arguments(smoke), {"state": "admitted", "run_id": "smoke"})
            + call(7, "ackcident_status", {"run_id": "smoke"}, review.status(smoke))),
    }


def artifacts(rows):
    return {table: {row[field]: sha256(row[field].encode()).hexdigest() for row in rows}
            for table, field in (("histories", "history_id"), ("failure_traces", "trace_id"))}


class WithdrawalTest(unittest.TestCase):
    def test_handoff_matches_original_and_interrupted_run(self):
        report = handoff()
        self.assertEqual(review.handoff(report, set())["recovery_ms"], 60_000)

    def test_frames_are_paired_and_bound_to_status(self):
        for mutate in (
            lambda r: r["withdrawal_transcript"][0].update(sha256="0" * 64),
            lambda r: r["rollback_transcript"][3].pop("text"),
            lambda r: r["rollback_transcript"].pop(),
            lambda r: r["rollback_transcript"].__setitem__(1, r["rollback_transcript"][3]),
            lambda r: r["rollback_transcript"].__setitem__(slice(2, 4), call(
                5, "ackcident_status", {"run_id": "other"}, review.status(r["cases"][49]))),
            lambda r: r["cases"][50].update(run_id="other"),
            lambda r: r["withdrawn"].update(phase="running"),
            lambda r: r["preserved_artifacts"]["histories"].popitem(),
            lambda r: r["restarts"][0].update(database_counts=[1, 0, 0]),
        ):
            report = handoff()
            mutate(report)
            with self.subTest(change=mutate.__code__.co_firstlineno), self.assertRaises(ValueError):
                review.handoff(report, set())

    def test_canary_rejects_repeated_seeds_and_shared_runs(self):
        rows = canary()
        seen = set()
        review.check_canary(rows, audit(50), seen)
        with self.assertRaisesRegex(ValueError, "repeated run"):
            review.check_canary(rows, audit(50), seen)
        rows[0].update(seed=1, key=rows[1]["key"])
        with self.assertRaisesRegex(ValueError, "canary"):
            review.check_canary(rows, audit(50), set())
