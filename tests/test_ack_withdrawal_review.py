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


def matrix():
    return [dict(case(cell, seed, f"prior_{backend}_{cell}_{seed}"), backend=backend, group="previous",
                 key=f"previous_{backend}_case_{cell}_{seed}") for backend in ("otp", "rabbitmq")
            for cell in range(8) for seed in range(125)]


def failure_and_retry():
    cases = matrix()
    rows = [cases[125 * cell + seed] for cell, seed in ((4, 15), (0, 98), (7, 42), (6, 48))]
    wave = []
    for number, row in enumerate(rows, start=1):
        wave += call(number, "ackcident_run", review.arguments(row), {"run_id": row["run_id"], "state": "admitted"})
    for number, row in enumerate(rows, start=5):
        body = review.status(row) if number > 5 else {"state": "running", "run_id": row["run_id"]}
        wave += call(number, "ackcident_status", {"run_id": row["run_id"]}, body)
    failed = {**rows[0], "state": "overdue", "elapsed_ms": 35069, "journal": ["running", None, None]}
    excluded = {"passed": False, "failure": {"kind": "AssertionError"},
                "failed_wave": {"backend": "otp", "stage": "previous", "wire": wave,
                                "observations": [{k: v for k, v in failed.items() if k != "backend"}]},
                "cases": [*rows[1:], failed]}
    counts = {row["run_id"]: row["database_counts"] for row in rows}
    retry = {"cases": rows[::-1], "passed": True, "changed_input": "conflict",
             "before_counts": counts, "after_counts": counts.copy(), "before_audit": audit(4), "audit": audit(4),
             "before_artifacts": artifacts(rows), "after_artifacts": artifacts(rows),
             "retries": {row["key"]: review.status(row) for row in rows}, "before": "A", "after": "B"}
    return excluded, retry


class WithdrawalMatrixTest(unittest.TestCase):
    def test_final_matrix_and_cleanup(self):
        report = {"cases": [{}] * 51 + matrix(), "audit": audit(2052), "remaining_broker_queues": 0,
                  "passed": True, "matrix_journal_runs": {"otp": 1000, "rabbitmq": 1000}}
        review.check_rollback(report, set())
        report["remaining_broker_queues"] = 1
        with self.assertRaises(ValueError):
            review.check_rollback(report, set())
        report["remaining_broker_queues"] = 0
        report["cases"].pop()
        with self.assertRaises(ValueError):
            review.check_rollback(report, set())

    def test_different_pool_and_same_candidate_required(self):
        first = {"pool": "first", "report_sha256": "a" * 64}
        report = {"pool": "second", "first_pool": first.copy(), "candidate": "A", "previous": "B",
                  "stage": "rollback", "previous_trials_per_cell": 125}
        review.check_link(report, first, "A", "B")
        for update in ({"pool": "first"}, {"candidate": "other"}, {"previous": "A"},
                       {"first_pool": first | {"report_sha256": "b" * 64}}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                review.check_link(report | update, first, "A", "B")

    def test_preserve_failure_and_derive_retry_inputs_from_wire(self):
        failure, retry = failure_and_retry()
        wave, elapsed = review.excluded_wave(failure)
        self.assertEqual(elapsed, 35069)
        review.check_retry(retry, wave, "A", "B", set())
        with self.assertRaises(ValueError):
            review.check_retry(retry, wave, "B", "A", set())
        failure["passed"] = True
        with self.assertRaises(ValueError):
            review.excluded_wave(failure)

    def test_retries_cannot_change_evidence_or_business_effects(self):
        for mutate in (lambda r: r.update(changed_input="accepted"),
                       lambda r: r["cases"][0].update(seed=99),
                       lambda r: r["before_artifacts"]["histories"].popitem(),
                       lambda r: r["after_counts"].popitem(),
                       lambda r: next(iter(r["retries"].values())).update(state="running")):
            failure, retry = failure_and_retry()
            wave, _ = review.excluded_wave(failure)
            mutate(retry)
            with self.subTest(change=mutate.__code__.co_firstlineno), self.assertRaises(ValueError):
                review.check_retry(retry, wave, "A", "B", set())
