"""Rehearse the Synapse qualification load with three processes on one Linux host."""

import argparse
import asyncio
from bisect import bisect_left
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
import json
from math import ceil
from pathlib import Path
import signal
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from disposable_postgres import disposable_postgres
from package_candidates import checksum
from qualification_runner import runner_configuration
from test_ack_limits import resident_peak
from test_m4_compat import commit
from test_synapse import EXECUTABLE, MODERN, ROOT, TOOLS, call, initialize_tools, prepare, start_probe


WORKSPACE = "scheduler_rehearsal"
INPUT = "inventory_scheduler_sample"
PROFILE = "inventory_scheduler_fixture"
CAPABILITIES = ("--scheduler-fixture", INPUT)
RATE = 20
SECONDS = 40
WARMUP = 2
LOSS_AT = 8
RESTART_AFTER = 5
LATENCY_BOUNDS_MS = (25, 50, 100, 150, 250, 500, 1_000, 2_000, 5_000, 15_000, 30_000)
LEDGER_PAGE_SIZE = 512


@dataclass(frozen=True)
class Workload:
    warmup: int
    seconds: int
    loss_at: int
    restart_after: int


@asynccontextmanager
async def worker(socket, directory, cpu):
    command = ["taskset", "--cpu-list", cpu, EXECUTABLE, "worker", "--slots", "8",
               socket, WORKSPACE, "actor", *CAPABILITIES]
    async with start_probe(command, directory) as wire:
        ready = json.loads(await asyncio.wait_for(wire.process.stdout.readline(), 8))
        assert ready["worker"] == "ready" and len(ready["owner"]) == 32, ready
        yield wire, ready["owner"]
        if wire.process.returncode is None:
            assert await wire.finish() == (b"", b"") and wire.process.returncode == 0


def database_time(cluster):
    return int(cluster.sql("SELECT floor(EXTRACT(EPOCH FROM clock_timestamp()) * 1000);", read_only=True))


def busiest_worker(cluster, owners):
    rows = cluster.sql("""
        SELECT lease_owner, count(*) FROM synapse_runs
        WHERE state = 'running' GROUP BY lease_owner;
        """, read_only=True).splitlines()
    counts = {owner: int(count) for owner, count in (row.split("|") for row in rows)}
    return max(range(len(owners)), key=lambda index: counts.get(owners[index], 0))


async def lose_and_restart(stack, workers, cluster, directory, pairs, start, report):
    await asyncio.sleep(max(0, start + WARMUP + LOSS_AT - monotonic()))
    slot = busiest_worker(cluster, [owner for _, owner in workers])
    original, owner = workers[slot]
    stopped = database_time(cluster)
    original.process.kill()
    await original.process.wait()
    assert original.process.returncode == -signal.SIGKILL
    abandoned = cluster.sql("""
        SELECT run_id FROM synapse_runs
        WHERE state = 'running' AND lease_owner = :'owner' ORDER BY run_id;
        """, variables=(("owner", owner),), read_only=True).splitlines()
    report["outage"] = {"stopped_at_ms": stopped, "abandoned": abandoned, "owner": owner}
    assert abandoned, "The trial must interrupt at least one running workflow"
    await asyncio.sleep(RESTART_AFTER)
    workers[slot] = await stack.enter_async_context(worker(cluster.socket, directory, pairs[slot]))
    report["outage"]["restarted_at_ms"] = database_time(cluster)


async def submit(wire, meta, pending, start, workload=None):
    warmup, seconds = (workload.warmup, workload.seconds) if workload else (WARMUP, SECONDS)
    for index in range((warmup + seconds) * RATE):
        scheduled = start + index / RATE
        await asyncio.sleep(max(0, scheduled - monotonic()))
        assert len(pending) < 32, "The client exceeded its bounded outstanding submissions"
        request_id = index + 10
        key = f"scheduler_{index:05d}"
        pending[request_id] = (key, scheduled, monotonic(), index < warmup * RATE)
        await wire.send({"id": request_id, "method": "tools/call", "params": {
            **meta, "name": "synapse_submit",
            "arguments": {"profile": PROFILE, "input_id": INPUT, "request_key": key},
        }})
        wire.events.clear()


async def collect(wire, pending, report):
    diagnostics = {}
    errors = {}
    for _ in range((report["warmup_seconds"] + report["seconds"]) * RATE):
        response = await wire.receive()
        key, scheduled, sent, warmup = pending.pop(response["id"])
        sample = {"request_key": key, "warmup": warmup, "send_delay_ms": (sent - scheduled) * 1000,
                  "submission_ms": (monotonic() - sent) * 1000}
        if "error" in response:
            report["unexpected_reply"] = {**sample, "reply": response}
            raise AssertionError(report["unexpected_reply"])
        result = response["result"]
        if result["isError"]:
            error = result["structuredContent"]
            assert error["code"] == "busy" and error["retry"] == "backoff", error
            correlation = error["correlation_id"]
            assert correlation not in errors
            errors[correlation] = error
            assert json.loads(result["content"][0]["text"]) == error
            diagnostic = await wire.diagnostic()
            correlation = diagnostic["correlation_id"]
            assert correlation not in diagnostics
            diagnostics[correlation] = diagnostic
            sample["error"] = error
        else:
            sample["run_id"] = result["structuredContent"]["run_id"]
            assert result["structuredContent"]["state"] == "queued", result
        report["submissions"].append(sample)
    assert errors == diagnostics, "Each busy response must have a matching redacted diagnostic"


async def observe_memory(workers, until, report):
    while monotonic() < until:
        for wire, owner in workers:
            if wire.process.returncode is None:
                peaks = report["worker_rss_kib"]
                peaks[owner] = max(peaks.get(owner, 0), resident_peak(wire.process.pid))
        await asyncio.sleep(0.5)


def ledger(cluster, *, timeout=5):
    rows = []
    actor, request_key = "", ""
    while True:
        records = cluster.sql("""
            SELECT json_build_object(
              'run_id', r.run_id, 'actor_id', r.actor_id, 'request_key', r.request_key, 'state', r.state,
              'artifact_id', r.artifact_id, 'generation', r.lease_generation,
              'events', (SELECT json_agg(json_build_array(
                e.kind, e.task_index, floor(EXTRACT(EPOCH FROM e.recorded_at) * 1000)::bigint,
                e.attempt_no, e.model_digest
              ) ORDER BY e.sequence_no) FROM synapse_events e WHERE e.run_id = r.run_id)
            )
            FROM (
              SELECT run_id, actor_id, request_key, state, artifact_id, lease_generation FROM synapse_runs
              WHERE workspace_id = 'scheduler_rehearsal'
                AND (actor_id, request_key) > (:'actor', :'request_key')
              ORDER BY actor_id, request_key LIMIT :page_size
            ) r
            ORDER BY r.actor_id, r.request_key;
            """, variables=(("actor", actor), ("request_key", request_key), ("page_size", LEDGER_PAGE_SIZE)),
            read_only=True, timeout=timeout)
        page = [json.loads(line) for line in records.splitlines()]
        rows.extend(page)
        if len(page) < LEDGER_PAGE_SIZE:
            return rows
        actor, request_key = page[-1]["actor_id"], page[-1]["request_key"]


def timed_dispatches(row, outage):
    ready = {}
    dispatched = {}
    completed = {}
    recovered = None
    samples = []
    for kind, step, timestamp, attempt, digest in row["events"]:
        if kind == "admitted":
            ready[0] = timestamp
        elif kind == "lease_reclaimed":
            assert recovered is None
            recovered = timestamp
        elif kind == "dispatched":
            assert len(digest) == 64 and step in ready
            eligible = ready[step]
            assert timestamp >= eligible
            disrupted = eligible <= outage["ended_at_ms"] and timestamp >= outage["stopped_at_ms"]
            samples.append({"step": step, "attempt": attempt, "delay_ms": timestamp - eligible,
                            "outage": disrupted})
            dispatched[step] = timestamp
        elif kind == "completed":
            assert step not in completed
            assert timestamp - dispatched[step] >= 95, (step, timestamp, dispatched[step])
            completed[step] = timestamp
            if step == 0:
                ready[1] = ready[2] = timestamp
            elif step in (1, 2) and 1 in completed and 2 in completed:
                ready[3] = timestamp
    assert set(completed) == {0, 1, 2, 3}
    assert sum(event[0] == "succeeded" for event in row["events"]) == 1
    return samples, recovered


def percentile(values, rank):
    values = sorted(values)
    return values[ceil(len(values) * rank / 100) - 1]


def histogram(values):
    counts = Counter(bisect_left(LATENCY_BOUNDS_MS, value) for value in values)
    return {
        "upper_bounds_ms": LATENCY_BOUNDS_MS,
        "bucket_counts": [counts[index] for index in range(len(LATENCY_BOUNDS_MS) + 1)],
    }


def verify(report):
    rows = report["ledger"]
    accepted = {sample["run_id"]: sample for sample in report["submissions"] if "run_id" in sample}
    assert len(accepted) == len(rows) == len({row["artifact_id"] for row in rows})
    assert all(row["actor_id"] == "actor" and row["state"] == "succeeded" for row in rows)
    assert {row["run_id"] for row in rows} == accepted.keys()
    outage = report["outage"]
    recoveries = {row["run_id"]: event[2] for row in rows for event in row["events"]
                  if event[0] == "lease_reclaimed"}
    assert recoveries.keys() == set(outage["abandoned"])
    outage["ended_at_ms"] = max(outage["restarted_at_ms"], max(recoveries.values()))
    outage["recoveries_ms"] = {key: timestamp - outage["stopped_at_ms"] for key, timestamp in recoveries.items()}
    assert all(0 <= elapsed <= 30_000 for elapsed in outage["recoveries_ms"].values())

    dispatches = []
    for row in rows:
        sample = accepted[row["run_id"]]
        assert sample["request_key"] == row["request_key"]
        timings, recovered = timed_dispatches(row, outage)
        assert row["generation"] == 1 + (recovered is not None)
        dispatches.extend({**entry, "run_id": row["run_id"], "warmup": sample["warmup"]} for entry in timings)
    report["dispatches"] = dispatches
    measured = [sample for sample in report["submissions"] if not sample["warmup"]]
    healthy = [sample["delay_ms"] for sample in dispatches if not sample["outage"] and not sample["warmup"]]
    disrupted = [sample["delay_ms"] for sample in dispatches if sample["outage"] and not sample["warmup"]]
    assert healthy and disrupted, "The trial must observe dispatch both during and outside the node outage"
    report["histograms"] = {
        "submission": histogram(sample["submission_ms"] for sample in measured),
        "dispatch_healthy": histogram(healthy),
        "dispatch_outage": histogram(disrupted),
        "queue_age": histogram(sample["delay_ms"] for sample in dispatches
                               if not sample["warmup"] and sample["step"] == 0 and sample["attempt"] == 1),
    }
    report["summary"] = {
        "submitted": len(measured), "accepted": sum("run_id" in sample for sample in measured),
        "busy": sum("error" in sample for sample in measured),
        "submit_p95_ms": percentile([sample["submission_ms"] for sample in measured], 95),
        "send_delay_p99_ms": percentile([sample["send_delay_ms"] for sample in measured], 99),
        "dispatch_p99_ms": percentile(healthy, 99),
        "outage_dispatch_p99_ms": percentile(disrupted, 99),
        "retried_dispatches": sum(sample["attempt"] > 1 for sample in dispatches if not sample["warmup"]),
    }
    assert len(measured) == RATE * report["seconds"]
    assert report["summary"]["submit_p95_ms"] < 150 and report["summary"]["dispatch_p99_ms"] < 1_000


async def rehearse(cluster, directory, report):
    cpu_list = report["runner"]["cpu_affinity"]
    assert len(cpu_list) >= 6, "The three local workers each need two available CPUs"
    pairs = [",".join(map(str, cpu_list[index:index + 2])) for index in range(0, 6, 2)]
    report["worker_cpu_pairs"] = pairs
    ordinary = [EXECUTABLE, "stdio-queue", cluster.socket, WORKSPACE, "actor", "inventory_baseline"]
    async with start_probe(ordinary, directory) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        await call(wire, meta, 4, "synapse_submit",
                   {"profile": PROFILE, "input_id": "inventory_baseline", "request_key": "unregistered_fixture"},
                   "invalid_input")
        assert await wire.finish() == (b"", b"")

    async with AsyncExitStack() as stack:
        workers = [await stack.enter_async_context(worker(cluster.socket, directory, cpu)) for cpu in pairs]
        command = [EXECUTABLE, "stdio-queue", cluster.socket, WORKSPACE, "actor", *CAPABILITIES]
        wire = await stack.enter_async_context(start_probe(command, directory))
        meta = await initialize_tools(wire, MODERN, TOOLS)
        await call(wire, meta, 4, "synapse_submit",
                   {"profile": "inventory_summary", "input_id": INPUT, "request_key": "unused_profile"},
                   "invalid_input")
        start = monotonic() + 0.1
        pending = {}
        async with asyncio.TaskGroup() as group:
            group.create_task(submit(wire, meta, pending, start))
            group.create_task(collect(wire, pending, report))
            group.create_task(lose_and_restart(stack, workers, cluster, directory, pairs, start, report))
            group.create_task(observe_memory(workers, start + WARMUP + SECONDS, report))
        assert not pending
        for _ in range(40):
            if cluster.sql("SELECT count(*) FROM synapse_runs WHERE state IN ('running','queued');",
                           read_only=True) == "0":
                break
            await asyncio.sleep(0.25)
        else:
            raise AssertionError("The admitted runs did not drain before reconciliation")
        report["ledger"] = ledger(cluster)
        assert await wire.finish() == (b"", b"")


def main(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"rehearsal": "three local workers and a socket-only database", "source_commit": commit(ROOT),
              "build_sha256": checksum(EXECUTABLE), "runner": runner_configuration(),
              "rate_per_second": RATE, "warmup_seconds": WARMUP, "seconds": SECONDS, "passed": False,
              "submissions": [], "worker_rss_kib": {}}
    try:
        with disposable_postgres() as cluster, TemporaryDirectory(prefix="alchemy-synapse-capacity-") as tmp:
            prepare(cluster)
            asyncio.run(rehearse(cluster, Path(tmp), report))
        verify(report)
        report["passed"] = True
    except Exception as failure:
        report["failure"] = {"kind": type(failure).__name__, "detail": repr(failure)[:4096]}
        raise
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("dist/syn-3-capacity-rehearsal.json"))
    main(parser.parse_args().output)
