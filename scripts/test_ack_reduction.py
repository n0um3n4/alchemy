"""Reduce a composite ACKcident schedule and verify a pinned regression."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory

from disposable_postgres import disposable_postgres
from test_ack_control import launch
from test_ack_lab import counts
from test_ackcident import LAB, REQUEST, TOOLS, binary, denied, finished, initialize_tools, records, start_probe, success
from check_stdio import MODERN


COMPOSITE = "worker_crash_before_and_after_commit"
AFTER_COMMIT = "worker_crash_after_commit"


async def reduce_on_backend(executable, cluster, cwd, port=None):
    state = cwd / "reduction"
    backend = "otp" if port is None else "rabbitmq"
    command = launch(executable, state, cluster, port)
    async with start_probe(command, cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        original = await success(wire, meta, 4, "ackcident_run", {
            **REQUEST, "scenario": COMPOSITE, "backend": backend, "request_key": "composite",
        })
        number, source = await asyncio.wait_for(finished(wire, meta, 4, original["run_id"]), 15)
        assert source["state"] == "completed" and source["attempt_count"] == 3
        request = {"run_id": original["run_id"], "request_key": "reduce_composite"}
        job = await success(wire, meta, number + 1, "ackcident_minimize", request)
        number, reduction = await asyncio.wait_for(finished(wire, meta, number + 1, job["run_id"]), 20)
        best = reduction["reduction"]["best_run_id"]
        assert reduction == {"run_id": job["run_id"], "state": "completed", "reduction": {
            "trials": 2, "budget_exhausted": False, "best_run_id": best,
        }}, reduction
        assert best not in {job["run_id"], original["run_id"]}
        repeated = await success(wire, meta, number + 1, "ackcident_minimize", request)
        assert repeated == {"run_id": job["run_id"], "state": "completed"}
        manifest = await success(wire, meta, number + 2, "ackcident_export_regression", {"run_id": job["run_id"]})
        assert manifest["scenario"] == AFTER_COMMIT and manifest["backend"] == backend
        assert manifest["seed"] == REQUEST["seed"] and manifest["retained_steps"] == ["after_commit"]
        assert manifest["expected_effects"] == 1 and manifest["variant"] == "idempotent"
        started_fixed = await success(wire, meta, number + 3, "ackcident_replay", {
            "run_id": best, "variant": "idempotent", "request_key": "fixed_child",
        })
        number, fixed = await asyncio.wait_for(finished(wire, meta, number + 3, started_fixed["run_id"]), 15)
        assert fixed["state"] == "completed" and fixed["attempt_count"] == 2
        await denied(wire, meta, number + 1, {"run_id": fixed["run_id"], "request_key": "minimize_clean"},
                     "needs_review", "review", tool="ackcident_minimize")
        assert await wire.finish() == (b"", b"") and wire.process.returncode == 0

    with closing(sqlite3.connect(state / "runs.sqlite")) as database:
        children = database.execute("""
            SELECT trial_run_id, recipe FROM reduction_trials
            JOIN run_recipes ON reduction_trials.workspace = run_recipes.workspace
                            AND trial_run_id = run_id
            WHERE parent_run_id = ?
        """, (job["run_id"],)).fetchall()
    scenarios = {json.loads(recipe)["schedule"]["scenario"]: child for child, recipe in children}
    assert scenarios[AFTER_COMMIT] == best and len(scenarios) == 2
    assert records(state / "runs.sqlite", "runs") == 5
    actual = {}
    for run_id, attempts, effects in ((source["run_id"], 3, 2), (best, 2, 2),
                                      (scenarios["no_fault"], 1, 1), (fixed["run_id"], 2, 1)):
        count = counts(cluster, run_id)
        assert count == {"deliveries": 1, "attempts": attempts, "effects": effects, "acknowledgements": 1}, count
        actual[run_id] = count
    return {"backend": backend, "source": source, "reduction": reduction, "manifest": manifest,
            "fixed": fixed, "database": actual, "wire": wire.events}


def verify_export(executable, cluster, cwd, report):
    manifest = cwd / "regression.json"
    manifest.write_text(json.dumps(report["manifest"]), encoding="utf8")
    original_worker = LAB / "ackcident_lab"
    state = cwd / "verification"
    base = [executable, "verify-regression", state, "lab", "--lab"]

    def verify(worker, error=None):
        process = subprocess.run([*base, worker, cluster.socket, manifest], cwd=cwd,
                                 timeout=40, capture_output=True)
        if error:
            assert process.returncode == 1 and not process.stdout, process
            assert json.loads(process.stderr)["code"] == error
            return None
        assert process.returncode == 0 and not process.stderr, process
        return json.loads(process.stdout)

    checked = verify(original_worker)
    assert checked["effects"] == 1
    assert counts(cluster, checked["run_id"])["effects"] == 1
    reverted_worker = cwd / "reverted_worker"
    reverted_worker.write_text(f"""#!/usr/bin/env python3
import os
import sys
args = sys.argv[1:]
assert args[0] == '--lease-stdin' and args[4] == 'idempotent'
args[4] = 'naive'
os.execv({str(original_worker)!r}, [{str(original_worker)!r}, *args])
""", encoding="utf8")
    reverted_worker.chmod(0o700)
    verify(reverted_worker, "needs_review")
    with closing(sqlite3.connect(state / "runs.sqlite")) as database:
        [(reverted_id,)] = database.execute("SELECT run_id FROM runs WHERE run_id <> ?", (checked["run_id"],)).fetchall()
    assert counts(cluster, reverted_id)["effects"] == 2
    edited = dict(report["manifest"], fixture_sha256="0" * 64)
    manifest.write_text(json.dumps(edited), encoding="utf8")
    verify(original_worker, "unsupported_schema")
    assert records(state / "runs.sqlite", "runs") == 2
    return {"fixed_effects": 1, "reverted_effects": 2, "edited_fixture": "unsupported_schema"}


async def main():
    with disposable_postgres() as cluster, TemporaryDirectory(prefix="alchemy-ack-reduce-") as temporary:
        cwd = Path(temporary)
        executable = binary()
        cluster.sql((LAB / "priv/lab.sql").read_text(encoding="utf8"))
        report = await reduce_on_backend(executable, cluster, cwd)
        report["verification"] = verify_export(executable, cluster, cwd, report)
    path = Path("dist/ack-2-reduction.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print("ACKcident: removed the pre-commit crash, replayed both workers, and caught a reverted fix")


if __name__ == "__main__":
    asyncio.run(main())
