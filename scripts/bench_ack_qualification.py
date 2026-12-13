"""Measure ACKcident's release workload on two disposable backends."""

import argparse
import asyncio
from hashlib import file_digest
import json
from math import ceil
import os
from pathlib import Path
import random
import secrets
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from disposable_postgres import Cluster, disposable_postgres
from disposable_rabbitmq import disposable_rabbitmq, verify_namespace
from qualification_runner import runner_configuration
from test_ack_beta import BOUNDARIES
from test_ack_limits import active, resident_peak
from test_ackcident import (LAB, MODERN, ROOT, TOOLS, check_tool_failure, checked_success,
                            initialize_tools, start_probe)


ACK = ROOT / "target/release/ackcident"
WORKER = LAB / "ackcident_lab"
CONCURRENCY = 4
TERMINAL = {"completed", "failed", "cancelled"}


async def measure_wave(wire, meta, state, cases, backend, request, *, backoffs=None, retry_admission=False):
    async def exchange(name, arguments):
        nonlocal request
        for attempt in range(5):
            request += 1
            response = await wire.request(request, "tools/call", {**meta, "name": name, "arguments": arguments})
            retry_busy = backoffs is not None and (name == "ackcident_status" or retry_admission)
            if not retry_busy or not response["result"]["isError"]:
                return checked_success(name, response["result"])
            correlation = await check_tool_failure(wire, response, "busy", "backoff")
            backoffs.append({"tool": name, "arguments": arguments, "correlation_id": correlation,
                             "attempt": attempt + 1})
            if attempt < 4:
                await asyncio.sleep(0.05)
        raise AssertionError(f"{name} remained busy after five attempts")

    pending = {}
    for case in cases:
        started = monotonic()
        accepted = await exchange("ackcident_run", {
            "scenario": case["scenario"], "variant": case["variant"], "backend": backend,
            "seed": case["seed"], "request_key": case["key"],
        })
        assert accepted["state"] == "admitted"
        pending[accepted["run_id"]] = (case, started)

    admitted = active(state)
    assert admitted <= CONCURRENCY
    results = []
    deadline = monotonic() + 35
    while pending and monotonic() < deadline:
        for run_id, (case, started) in list(pending.items()):
            status = await exchange("ackcident_status", {"run_id": run_id})
            if status["state"] in TERMINAL:
                results.append({**case, **status, "elapsed_ms": round((monotonic() - started) * 1000)})
                pending.pop(run_id)
        if pending:
            await asyncio.sleep(0.025)
    results.extend({**case, "run_id": run_id, "state": "overdue",
                    "elapsed_ms": round((monotonic() - started) * 1000)}
                   for run_id, (case, started) in pending.items())
    return request, results, admitted


def workload(per_cell):
    cases = [
        {"scenario": scenario, "variant": variant, "seed": trial, "key": f"case_{index}_{trial}"}
        for index, (scenario, variant) in enumerate(
            (scenario, variant) for scenario in BOUNDARIES for variant in ("naive", "idempotent")
        )
        for trial in range(per_cell)
    ]
    random.Random(87231).shuffle(cases)
    return cases


async def run_backend(state, cluster, backend, per_cell, *, port=None):
    args = [ACK, "stdio", state, f"qualify_{backend}", "--lab", WORKER, cluster.socket]
    if port:
        args.extend(["--rabbitmq", str(port)])
    cases = workload(per_cell)
    started = monotonic()
    async with start_probe(args, state.parent) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        discovery_ms = round((monotonic() - started) * 1000)
        warmup = [{**case, "key": f"warm_{index}"} for index, case in enumerate(cases[:CONCURRENCY])]
        backoffs = []
        request, first, _ = await measure_wave(wire, meta, state, warmup, backend, 10, backoffs=backoffs)
        results = []
        maximum_active = 0
        high_water = resident_peak(wire.process.pid)
        for offset in range(0, len(cases), CONCURRENCY):
            request, wave, admitted = await measure_wave(
                wire, meta, state, cases[offset:offset + CONCURRENCY], backend, request,
                backoffs=backoffs,
            )
            results.extend(wave)
            maximum_active = max(maximum_active, admitted)
            high_water = max(high_water, resident_peak(wire.process.pid))
            if any(case["state"] == "overdue" for case in wave):
                break
        assert await wire.finish() == (b"", b"")
    return {"discovery_ms": discovery_ms, "warmup": first, "cases": results, "documented_backoffs": backoffs,
            "maximum_observed_active": maximum_active, "controller_peak_rss_kib": high_water,
            "active_after_eof": active(state)}


def broker_worker(distribution, socket, state, host_net, per_cell, uid, gid):
    verify_namespace(int(host_net))
    mapping = Path("/proc/self/uid_map").read_text().split()
    if os.getuid() == 0 and mapping[:2] == ["0", "0"]:
        assert int(uid) > 0 and int(gid) > 0
        os.setgroups([])
        os.setgid(int(gid))
        os.setuid(int(uid))
    binaries = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    cluster = Cluster(binaries, Path(socket))
    started = monotonic()
    with disposable_rabbitmq(Path(distribution), int(host_net)) as broker:
        broker_start_ms = round((monotonic() - started) * 1000)
        result = asyncio.run(run_backend(Path(state), cluster, "rabbitmq", int(per_cell), port=broker.port))
        result["broker_start_ms"] = broker_start_ms
        result["remaining_broker_queues"] = len(broker.queues())
        print(json.dumps(result))


def independent_counts(cluster):
    rows = cluster.sql("""
        SELECT d.run_id, d.attempts, d.acknowledged::integer, count(e.attempt)
        FROM ackcident_lab.deliveries d LEFT JOIN ackcident_lab.effects e USING (run_id)
        GROUP BY d.run_id;
        """, role="ackcident_observer", read_only=True)
    return {key: tuple(map(int, counts)) for key, *counts in (row.split("|") for row in rows.splitlines())}


def summarize(report, counts, per_cell):
    durations = sorted(case["elapsed_ms"] for case in report["cases"])
    for case in [*report["warmup"], *report["cases"]]:
        delta = BOUNDARIES[case["scenario"]][case["variant"]]
        expected = (len(delta), 1, sum(delta))
        actual = counts.get(case["run_id"])
        case["database_counts"] = actual
        case["matched"] = actual == expected and case["state"] == "completed"
    expected_runs = {case["run_id"] for case in [*report["warmup"], *report["cases"]]}
    unmatched_database_runs = sorted(set(counts) - expected_runs)
    summary = {
        "recorded_trials": len(durations),
        "completed_trials": sum(case["state"] == "completed" for case in report["cases"]),
        "mismatches": sum(not case["matched"] for case in report["cases"]),
        "unmatched_database_runs": unmatched_database_runs,
        "latency_ms": {f"p{percentile}": durations[ceil(len(durations) * percentile / 100) - 1]
                       for percentile in (50, 95, 99)},
        "maximum_ms": max(durations),
    }
    return {
        **summary,
        "passed": len(durations) == per_cell * 8 and summary["mismatches"] == 0
        and not unmatched_database_runs
        and all(case["matched"] for case in report["warmup"])
        and report["maximum_observed_active"] == CONCURRENCY
        and summary["latency_ms"]["p95"] <= 5000 and summary["latency_ms"]["p99"] <= 10000
        and summary["maximum_ms"] <= 30000 and report["active_after_eof"] == 0
        and report.get("remaining_broker_queues", 0) == 0,
    }


def main(args):
    runner = runner_configuration()
    if args.reference_runner:
        assert args.per_cell == 125 and len(runner["cpu_affinity"]) == 4, runner
        assert runner["cgroup_limits_bytes"] == {"memory.max": 8 * 1024**3, "memory.swap.max": 0}, runner

    reports = {}
    summaries = {}
    versions = {}
    with TemporaryDirectory(prefix="alchemy-ack-qualification-") as directory:
        state = Path(directory)
        for backend in ("otp", "rabbitmq"):
            started = monotonic()
            with disposable_postgres() as cluster:
                cluster.sql((LAB / "priv/lab.sql").read_text(encoding="utf8"))
                database_setup_ms = round((monotonic() - started) * 1000)
                if backend == "otp":
                    report = asyncio.run(run_backend(state / backend, cluster, backend, args.per_cell))
                else:
                    report = run_broker(args, cluster, state / backend, reports)
                report["database_setup_ms"] = database_setup_ms
                reports[backend] = report
                summaries[backend] = summarize(report, independent_counts(cluster), args.per_cell)
                versions[backend] = cluster.sql("SHOW server_version;", read_only=True)
    binaries = {}
    for component, path in (("controller", ACK), ("worker", WORKER)):
        with path.open("rb") as executable:
            binaries[component] = file_digest(executable, "sha256").hexdigest()
    observation = {
        "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "build_sha256": binaries, "postgresql": versions, "concurrency": CONCURRENCY,
        "trials_per_cell": args.per_cell, "runner": runner,
        "quantile_method": "nearest rank", "warm_cache": "four unmeasured admission probes per backend",
        "summaries": summaries, "runs": reports,
    }
    path = Path("dist/ack-3-workload.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(observation, indent=2) + "\n", encoding="utf8")
    print(json.dumps(summaries, indent=2))
    assert all(summary["passed"] for summary in summaries.values())


def run_broker(args, cluster, state, prior):
    host_net = Path("/proc/self/ns/net").stat().st_ino
    result = subprocess.run(
        [*shlex.split(args.namespace), sys.executable, __file__, "--inner", args.rabbitmq_root.resolve(),
         cluster.socket, state, str(host_net), str(args.per_cell), str(os.getuid()), str(os.getgid())],
        capture_output=True, timeout=720,
    )
    if result.returncode or result.stderr:
        path = Path("dist") / f"ack-3-failed-{secrets.token_hex(8)}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        evidence = {
            "completed_backends": prior, "returncode": result.returncode,
            "diagnostics": result.stderr.decode(errors="replace")[-8192:],
        }
        path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
        raise AssertionError((path, evidence["diagnostics"]))
    return json.loads(result.stdout)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inner"]:
        broker_worker(*sys.argv[2:])
        raise SystemExit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rabbitmq-root", required=True, type=Path)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--per-cell", type=int, choices=range(1, 126), default=125)
    parser.add_argument("--reference-runner", action="store_true",
                        help="Require the full workload within the four-CPU, 8 GiB reference limits.")
    main(parser.parse_args())
