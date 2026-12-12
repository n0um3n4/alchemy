"""Exercise the OTP worker using disposable PostgreSQL and independent SQL counts."""

import argparse
import json
from pathlib import Path
import subprocess

from disposable_postgres import disposable_postgres


ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "elixir/ackcident"
CONTROL = "no_fault"
PRE_COMMIT = "worker_crash_before_commit"
CRASH = "worker_crash_after_commit"
POST_ACK = "worker_crash_after_ack"


def run(lab, run_id, scenario, variant):
    result = subprocess.run(
        [LAB / "ackcident_lab", lab.socket, run_id, scenario, variant],
        capture_output=True, text=True, check=True, timeout=15,
    )
    assert result.stderr == "", result.stderr
    return [json.loads(line) for line in result.stdout.splitlines()]


def counts(lab, run_id):
    values = lab.sql("""
        SELECT count(*), max(attempts),
               (SELECT count(*) FROM ackcident_lab.effects WHERE run_id = :'run'),
               count(*) FILTER (WHERE acknowledged)
        FROM ackcident_lab.deliveries WHERE run_id = :'run';
        """, role="ackcident_observer", read_only=True, variables=(("run", run_id),))
    return dict(zip(("deliveries", "attempts", "effects", "acknowledgements"),
                    map(int, values.split("|")), strict=True))


def check_ledger():
    results = {}
    with disposable_postgres() as lab:
        assert lab.sql("SHOW listen_addresses;") == ""
        lab.sql((LAB / "priv/lab.sql").read_text(encoding="utf8"))
        version = lab.sql("SHOW server_version;")
        composite = "worker_crash_before_and_after_commit"

        for case, scenario, variant, expected in (
            ("control", CONTROL, "naive", [("committed", 1)]),
            ("before_commit", PRE_COMMIT, "naive", [("aborted", 0), ("committed", 1)]),
            ("before_commit_fixed", PRE_COMMIT, "idempotent", [("aborted", 0), ("committed", 1)]),
            ("duplicate", CRASH, "naive", [("committed", 1), ("committed", 1)]),
            ("deduplicated", CRASH, "idempotent", [("committed", 1), ("committed", 0)]),
            ("after_ack", POST_ACK, "naive", [("committed", 1)]),
            ("after_ack_fixed", POST_ACK, "idempotent", [("committed", 1)]),
            ("composite", composite, "naive", [("aborted", 0), ("committed", 1), ("committed", 1)]),
            ("composite_fixed", composite, "idempotent", [("aborted", 0), ("committed", 1), ("committed", 0)]),
        ):
            events = run(lab, case, scenario, variant)
            assert events == [
                {"type": "attempt", "attempt": attempt, "outcome": outcome, "delta": delta,
                 "crashed": attempt <= (2 if scenario == composite else int(scenario != CONTROL))}
                for attempt, (outcome, delta) in enumerate(expected, start=1)
            ] + [{"type": "finished", "acknowledged": True}], events
            database = counts(lab, case)
            assert database == {
                "deliveries": 1, "attempts": len(expected),
                "effects": sum(delta for _, delta in expected), "acknowledgements": 1,
            }, database
            results[case] = {"frames": events, "database": database}

        assert run(lab, "duplicate", CRASH, "naive") == [{"type": "failed", "code": "conflict"}]
        assert counts(lab, "duplicate") == results["duplicate"]["database"]

        lab.sql("REVOKE SELECT ON ackcident_lab.attempt_audit FROM ackcident_observer;")
        events = run(lab, "uncertain", CRASH, "naive")
        assert events == [
            {"type": "attempt", "attempt": 1, "outcome": "unknown", "delta": None, "crashed": True},
            {"type": "finished", "acknowledged": False},
        ], events
        database = counts(lab, "uncertain")
        assert database == {"deliveries": 1, "attempts": 1, "effects": 1, "acknowledgements": 0}
        results["uncertain"] = {"frames": events, "database": database}
    return {"profile": "otp_reservations_v1", "postgresql": version, "cases": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Save the synthetic rollout observations")
    options = parser.parse_args()
    report = check_ledger()
    if options.output is not None:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf8")
    for case, result in report["cases"].items():
        print(f"ACK-1 {case}: {result['database']}")
