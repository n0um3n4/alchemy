"""Cycle both disposable ACKcident backends across controller restarts."""

import argparse
import asyncio
from contextlib import closing
from hashlib import file_digest
from itertools import product
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from bench_ack_qualification import ACK, WORKER, independent_counts, measure_wave, runner_configuration
from disposable_postgres import Cluster, disposable_postgres
from disposable_rabbitmq import disposable_rabbitmq, verify_namespace
from test_ack_beta import BOUNDARIES
from test_ack_control import (connection_count, decision, hold_effect_writes, launch, until,
                              writer_waiting)
from test_ack_limits import active
from test_ackcident import (LAB, MODERN, ROOT, TOOLS, initialize_tools, read_artifact,
                            start_probe, success)


CELLS = tuple(product(BOUNDARIES, ("naive", "idempotent")))
DURATION = 2 * 60 * 60
RESTARTS = 20


def save(output, report):
    staged = output.with_suffix(".next")
    staged.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    staged.replace(output)


async def interrupt(wire, meta, state, cluster, broker, index, request_id):
    backend = "otp" if index % 2 == 0 else "rabbitmq"
    before_commit = index % 4 < 2
    phase = "running" if before_commit else "reconciling"
    request = {"scenario": "no_fault", "variant": "naive", "backend": backend,
               "seed": index, "request_key": f"restart_{index}"}
    if before_commit:
        async with hold_effect_writes(cluster):
            admitted = await success(wire, meta, request_id, "ackcident_run", request)
            await until(lambda: writer_waiting(cluster))
            if backend == "rabbitmq":
                await until(lambda: len(broker.queues()) == 1)
            await stop_controller(wire, state, admitted["run_id"], phase)
    else:
        with closing(sqlite3.connect(state / "artifacts.sqlite")) as lock, lock:
            lock.execute("BEGIN IMMEDIATE")
            admitted = await success(wire, meta, request_id, "ackcident_run", request)
            await until(lambda: decision(state, admitted["run_id"])[0] == phase)
            await stop_controller(wire, state, admitted["run_id"], phase)
    return {"run_id": admitted["run_id"], "backend": backend, "phase": phase,
            "expected_counts": (1, 0, 0) if before_commit else (1, 1, 1)}


async def stop_controller(wire, state, run_id, phase):
    assert decision(state, run_id) == (phase, None, None)
    wire.process.kill()
    await asyncio.wait_for(wire.process.wait(), 5)


async def recovered(wire, meta, state, cluster, broker, loss, restarted):
    run_id = loss["run_id"]
    status = await success(wire, meta, 4, "ackcident_status", {"run_id": run_id})
    journal = decision(state, run_id)
    assert status == {"run_id": run_id, "state": "failed", "attempt_count": 0}
    assert journal[0] == "failed" and journal[1] is not None and journal[2] == "needs_review"
    await until(lambda: connection_count(cluster) == "0" and not broker.queues())
    counts = independent_counts(cluster).get(run_id)
    elapsed_ms = round((monotonic() - restarted) * 1000)
    assert counts == loss["expected_counts"] and elapsed_ms <= 60_000
    return {**loss, "recovery_ms": elapsed_ms, "status": status, "failure_code": journal[2],
            "database_counts": counts, "open_connections": 0, "remaining_queues": 0}


def audit(cases_by_journal, cluster, report):
    expected = {item["run_id"]: item["expected_counts"] for item in report["restarts"]}
    for state, cases in cases_by_journal.items():
        artifacts = state / "artifacts.sqlite"
        for case in cases:
            assert case["state"] == "completed", case
            run_id = case["run_id"]
            effects = BOUNDARIES[case["scenario"]][case["variant"]]
            assert run_id not in expected
            expected[run_id] = (len(effects), 1, sum(effects))
            history = read_artifact(artifacts, "histories", case["history_id"])
            trace = read_artifact(artifacts, "failure_traces", case["trace_id"])
            assert history["run_id"] == trace["run_id"] == run_id
            assert history["payload"]["complete"]
            assert [row["result"] for row in history["payload"]["operations"]] == effects
            assert sum(row["event"] == "committed" for row in trace["payload"]["events"]) == sum(effects)
        with closing(sqlite3.connect(artifacts)) as connection:
            for table in ("histories", "failure_traces"):
                assert connection.execute(f"SELECT count(*) FROM {table}").fetchone() == (len(cases),)
    counts = independent_counts(cluster)
    mismatches = sorted(run_id for run_id in expected.keys() | counts.keys()
                        if expected.get(run_id) != counts.get(run_id))
    report["audit"] = {"runs_reconciled": len(expected), "mismatched_runs": mismatches,
                       "active_leases": sum(active(state) for state in cases_by_journal),
                       "connections": int(connection_count(cluster))}
    assert report["audit"] == {"runs_reconciled": len(expected), "mismatched_runs": [],
                               "active_leases": 0, "connections": 0}


async def soak(cluster, broker, cwd, output, report):
    state = cwd / "state"
    restarts = report["target_restarts"]
    duration = report["target_seconds"]
    spacing = 1 if report["smoke"] else 18
    started = monotonic()
    loss = None
    wave = 0
    for index in range(restarts + 1):
        restarted = monotonic()
        async with start_probe(launch(ACK, state, cluster, broker.port), cwd) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            if loss:
                report["restarts"].append(await recovered(wire, meta, state, cluster, broker, loss, restarted))
                save(output, report)
                print(f"Reconciled {index}/{restarts} controller restarts", flush=True)
            if index == restarts:
                assert await wire.finish() == (b"", b"")
                break

            deadline = started + (index + 1) * duration / restarts
            request_id = 10
            while monotonic() < deadline:
                wake = min(deadline, monotonic() + spacing)
                backend = "otp" if wave % 2 == 0 else "rabbitmq"
                offset = (wave // 2 % 4) * 2
                cells = CELLS[offset:offset + 2]
                cases = [{"scenario": scenario, "variant": variant, "seed": wave,
                          "key": f"wave_{wave}_{index}"} for index, (scenario, variant) in enumerate(cells)]
                request_id, completed, _ = await measure_wave(wire, meta, state, cases, backend, request_id)
                report["cases"].extend({**case, "backend": backend} for case in completed)
                assert all(case["state"] == "completed" for case in completed), completed
                wire.events.clear()
                wave += 1
                await asyncio.sleep(max(0, wake - monotonic()))
            loss = await interrupt(wire, meta, state, cluster, broker, index, request_id + 1)
    report["elapsed_seconds"] = monotonic() - started
    assert report["elapsed_seconds"] >= duration and len(report["restarts"]) == restarts
    if not report["smoke"]:
        cells = {(row["backend"], row["scenario"], row["variant"]) for row in report["cases"]}
        assert cells == {
            (backend, scenario, variant) for backend in ("otp", "rabbitmq") for scenario, variant in CELLS
        }
    audit({state: report["cases"]}, cluster, report)
    assert not broker.queues()


def execute(distribution, socket, output, outer, uid, gid, smoke):
    verify_namespace(int(outer))
    mapping = Path("/proc/self/uid_map").read_text().split()
    if os.getuid() == 0 and mapping[:2] == ["0", "0"]:
        assert int(uid) > 0 and int(gid) > 0
        os.setgroups([])
        os.setgid(int(gid))
        os.setuid(int(uid))
    pg_bin = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    cluster = Cluster(pg_bin, Path(socket))
    binaries = {}
    for name, path in (("controller", ACK), ("worker", WORKER)):
        with path.open("rb") as executable:
            binaries[name] = file_digest(executable, "sha256").hexdigest()
    report = {
        "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "build_sha256": binaries, "postgresql": cluster.sql("SHOW server_version;", read_only=True),
        "runner": runner_configuration(), "smoke": smoke == "True",
        "target_seconds": 12 if smoke == "True" else DURATION,
        "target_restarts": 4 if smoke == "True" else RESTARTS,
        "restarts": [], "cases": [], "passed": False,
    }
    try:
        with disposable_rabbitmq(Path(distribution), int(outer)) as broker, TemporaryDirectory(
                prefix="alchemy-ack-soak-") as directory:
            asyncio.run(soak(cluster, broker, Path(directory), output, report))
        report["passed"] = True
    finally:
        save(output, report)


def main(args):
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    outer = Path("/proc/self/ns/net").stat().st_ino
    with disposable_postgres() as cluster:
        cluster.sql((LAB / "priv/lab.sql").read_text(encoding="utf8"))
        subprocess.run([*shlex.split(args.namespace), sys.executable, __file__, "--inner",
                        args.rabbitmq_root.resolve(), cluster.socket, output, str(outer),
                        str(os.getuid()), str(os.getgid()), str(args.smoke)],
                       check=True, timeout=DURATION + 300)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inner"]:
        distribution, socket, output, outer, uid, gid, smoke = sys.argv[2:]
        execute(distribution, socket, Path(output), outer, uid, gid, smoke)
        raise SystemExit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rabbitmq-root", required=True, type=Path)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--output", type=Path, default=Path("dist/ack-3-soak.json"))
    parser.add_argument("--smoke", action="store_true")
    main(parser.parse_args())
