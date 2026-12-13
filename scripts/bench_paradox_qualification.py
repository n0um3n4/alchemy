"""Measure durable Paradox verdicts and cancellation on independently labeled synthetic histories."""

import argparse
import asyncio
from collections import Counter
from contextlib import closing
from hashlib import file_digest, sha256
import json
from math import ceil
import os
from pathlib import Path
import random
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns

from qualification_runner import runner_configuration
from test_ack_limits import resident_peak
from test_m4_compat import commit
from test_paradox import MODEL, MODERN, ROOT, TOOLS, cli, initialize_tools, start_probe
from test_paradox_beta import history, is_legal, operation


EXE = ROOT / "target/release/paradox"
CONCURRENCY = 4
TRIALS = 3
WARMUP_SECONDS = 60
SEED = 519_447


def reservation(sample, randomizer):
    start = randomizer.randrange(1_000)
    duplicate = sample % 2 == 0
    operations = [
        {"op_id": f"op_{step}", "client_id": "worker", "action": "reserve",
         "key": f"order_{0 if duplicate and step == 2047 else step}",
         "start_tick": start + 2 * step, "end_tick": start + 2 * step + 1,
         "outcome": "committed", "result": 1}
        for step in range(2_048)
    ]
    source = history(f"reservation_{sample}", operations)
    source["payload"]["model"] = MODEL
    return source, ("violated", "duplicate_effect") if duplicate else ("satisfied", "no_duplicate")


def register(sample, randomizer):
    offset = randomizer.randrange(1_000)
    operations = []
    for group in range(3):
        first = randomizer.randrange(1, 10_000)
        second = first + 1
        start = offset + group * 10
        operations.extend([
            operation(f"write_{group}_a", start, start + 5, value=first),
            operation(f"write_{group}_b", start + 1, start + 6, value=second),
            operation(f"read_{group}", start + 2, start + 7, result=first),
        ])
    correct = sample % 2 == 0
    operations.append(operation("read_final", offset + 30, offset + 31, result=second if correct else -1))
    return history(f"register_{sample}", operations), (
        ("satisfied", "legal_order") if correct else ("violated", "no_legal_order")
    )


def overlap(sample, randomizer):
    start = randomizer.randrange(100_000)
    operations = [operation(f"op_{index:02d}", start + index, start + 24 + index, value=index + 1)
                  for index in range(23)]
    restricted = sample % 2 == 0
    result = -1 if restricted else 23
    operations.append(operation("read_final", start + 23, start + 47, result=result))
    return history(f"overlap_{sample}", operations), (
        ("inconclusive", "budget_exhausted") if restricted else ("satisfied", "legal_order")
    )


WORKLOADS = {
    "reservation": (reservation, 2_000, 24, 95, 150),
    "register": (register, 2_000, 500, 95, 250),
    "overlap": (overlap, 200, 200, 99, 2_500),
}


def load(cwd, state, plan):
    file = cwd / "history.json"
    fingerprints = []
    for source, _ in plan:
        raw = json.dumps(source, separators=(",", ":")).encode()
        file.write_bytes(raw)
        identifier = source["artifact_id"]
        assert cli(EXE, cwd, "import", state, "lab", file) == {"history_id": identifier}
        assert cli(EXE, cwd, "grant", state, "lab", identifier) == {"history_id": identifier, "granted": True}
        fingerprints.append(sha256(raw).hexdigest())
    return fingerprints


async def wave(wire, meta, cases, first):
    pending = {}
    for number, (source, expected) in enumerate(cases, first):
        identifier = source["artifact_id"]
        pending[number] = (identifier, expected, source["payload"]["model"], perf_counter_ns())
        await wire.send({"id": number, "method": "tools/call", "params": {
            **meta, "name": "paradox_check", "arguments": {"history_id": identifier},
        }})
    results = []
    for _ in cases:
        response = await wire.receive()
        identifier, expected, model, started = pending.pop(response["id"])
        elapsed = (perf_counter_ns() - started) / 1_000_000
        result = response["result"]["structuredContent"]
        results.append({
            "history_id": identifier, "model": model, "expected": expected, "elapsed_ms": elapsed,
            "observed": result, "correct": not response["result"]["isError"]
            and result["model"] == model and (result["verdict"], result["reason"]) == expected,
        })
        if response["result"]["isError"]:
            assert await wire.diagnostic() == result
    return results


def verify_witness(source, outcome, witness):
    operations = source["payload"]["operations"]
    if outcome == "duplicate_effect":
        return witness == ["op_0", "op_2047"]
    if outcome == "legal_order":
        return is_legal(witness, {row["op_id"]: row for row in operations})
    if outcome == "no_legal_order":
        return witness == [row["op_id"] for row in operations]
    return witness == []


def durable_results(state, plan, results, build):
    by_id = {source["artifact_id"]: source for source, _ in plan}
    with closing(sqlite3.connect((state / "artifacts.sqlite").as_uri() + "?mode=ro", uri=True)) as table:
        for sample in results:
            if "verdict_id" not in sample["observed"]:
                sample["durable"] = False
                continue
            row = table.execute(
                """SELECT bytes, history_id, build_sha256, expanded_states, scratch_bytes
                   FROM verdicts JOIN verdict_analyses USING (workspace, artifact_id)
                   WHERE workspace = ? AND artifact_id = ?""",
                ("lab", sample["observed"]["verdict_id"]),
            ).fetchone()
            if row is None:
                sample["durable"] = False
                continue
            raw, source, observed_build, states, scratch = row
            verdict = json.loads(raw)["payload"]
            sample.update({"durable": source == sample["history_id"] and observed_build == build
                           and all(verdict[key] == sample["observed"][key] for key in ("model", "verdict", "reason"))
                           and verify_witness(by_id[source], verdict["reason"], verdict["witness_op_ids"]),
                           "expanded_states": states, "scratch_bytes": scratch,
                           "artifact_sha256": sha256(raw).hexdigest()})


async def warmup(work, seed, smoke):
    with TemporaryDirectory(prefix="paradox-warm-", dir=work) as tmp:
        cwd = Path(tmp)
        state = cwd / "state"
        rng = random.Random(seed)
        plan = [generate(number, rng) for generate in (reservation, register, overlap) for number in range(4)]
        load(cwd, state, plan)
        rounds = 0
        async with start_probe([EXE, "stdio", state, "lab"], cwd) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            started = monotonic()
            while not rounds or (not smoke and monotonic() - started < WARMUP_SECONDS):
                first = rounds % 3 * CONCURRENCY
                checked = await wave(wire, meta, plan[first:first + CONCURRENCY], 4 + rounds * CONCURRENCY)
                assert all(sample["correct"] for sample in checked), checked
                rounds += 1
                wire.events.clear()
            elapsed = monotonic() - started
            peak = resident_peak(wire.process.pid)
            assert await wire.finish() == (b"", b"")
        return {"elapsed_seconds": elapsed, "requests": rounds * CONCURRENCY, "peak_rss_kib": peak}


async def test_batch(work, plan, build):
    with TemporaryDirectory(prefix="paradox-batch-", dir=work) as tmp:
        cwd = Path(tmp)
        state = cwd / "state"
        digests = load(cwd, state, plan)
        digest_by_id = {row[0]["artifact_id"]: checksum for row, checksum in zip(plan, digests, strict=True)}
        results = []
        async with start_probe([EXE, "stdio", state, "lab"], cwd) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            for offset in range(0, len(plan), CONCURRENCY):
                results.extend(await wave(wire, meta, plan[offset:offset + CONCURRENCY], 4 + offset))
            peak = resident_peak(wire.process.pid)
            assert await wire.finish() == (b"", b"")
        durable_results(state, plan, results, build)
        for row in results:
            row["history_sha256"] = digest_by_id[row["history_id"]]
        return results, peak


def cancellation(work, seed):
    with TemporaryDirectory(prefix="paradox-cancel-", dir=work) as tmp:
        cwd = Path(tmp)
        source, expected = overlap(0, random.Random(seed))
        assert expected == ("inconclusive", "budget_exhausted")
        (cwd / "history.json").write_text(json.dumps(source), encoding="utf8")
        result = subprocess.run(
            ["cargo", "test", "--locked", "--release", "-p", "paradox", "--offline",
             "qualification::cancel_during_expansion", "--", "--ignored", "--exact"],
            cwd=ROOT, env={**os.environ, "ALCHEMY_PARADOX_CANCEL_DIRECTORY": str(cwd)},
            capture_output=True, text=True, timeout=180,
        )
        assert result.returncode == 0 and "1 passed" in result.stdout, (result.stdout, result.stderr)
        observations = json.loads((cwd / "observations.json").read_text())
        with closing(sqlite3.connect((cwd / "state/artifacts.sqlite").as_uri() + "?mode=ro", uri=True)) as table:
            counts = {name: table.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                      for name in ("verdicts", "verdict_analyses", "verdict_timings")}
        assert not any(counts.values())
        observations["publications"] = counts
        return observations


def quantiles(samples):
    ordered = sorted(samples)
    return {f"p{rank}": ordered[ceil(len(ordered) * rank / 100) - 1] for rank in (50, 95, 99)}


async def trial(work, index, report, build, smoke):
    seed = SEED + index
    report["seed"] = seed
    report["warmup"] = await warmup(work, seed, smoke)
    report["workloads"] = {}
    rng = random.Random(seed)
    for kind, (generate, total, batch, rank, limit) in WORKLOADS.items():
        samples = []
        peaks = []
        summary = {"samples": samples, "batch_peaks_kib": peaks}
        report["workloads"][kind] = summary
        total = CONCURRENCY * 2 if smoke else total
        for first in range(0, total, batch):
            cases = [generate(number, rng) for number in range(first, min(first + batch, total))]
            checked, peak = await test_batch(work, cases, build)
            samples.extend(checked)
            peaks.append(peak)
        quantile = quantiles([sample["elapsed_ms"] for sample in samples])
        summary.update({"latency_ms": quantile, "target_ms": limit, "target_percentile": rank,
                        "verdicts": dict(Counter(sample["observed"].get("verdict", "error") for sample in samples)),
                        "incorrect": sum(not (sample["correct"] and sample["durable"]) for sample in samples)})
        summary["passed"] = len(samples) == total and not summary["incorrect"] and quantile[f"p{rank}"] < limit
        print(kind, quantile, summary["verdicts"], flush=True)

    cancelled = cancellation(work, seed)
    cancelled["latency_ms"] = quantiles(cancelled["samples_ms"])
    cancelled["passed"] = len(cancelled["samples_ms"]) == 100 and cancelled["latency_ms"]["p99"] < 100
    report["cancellation"] = cancelled
    report["peak_rss_kib"] = max([report["warmup"]["peak_rss_kib"], cancelled["peak_rss_kib"]] +
                                 [peak for group in report["workloads"].values() for peak in group["batch_peaks_kib"]])
    report["passed"] = (report["peak_rss_kib"] < 512 * 1024 and cancelled["passed"]
                        and all(group["passed"] for group in report["workloads"].values()))
    print("cancellation", cancelled["latency_ms"], "peak RSS KiB", report["peak_rss_kib"], flush=True)


def main(args):
    runner = runner_configuration()
    runner["storage"] = json.loads(subprocess.check_output(
        ["findmnt", "--json", "--output", "SOURCE,FSTYPE", "--target", args.scratch]))["filesystems"]
    if args.reference_runner:
        assert not args.smoke and len(runner["cpu_affinity"]) == 4, runner
        assert runner["cgroup_limits_bytes"] == {"memory.max": 8 * 1024**3, "memory.swap.max": 0}, runner
    with EXE.open("rb") as executable:
        build = file_digest(executable, "sha256").hexdigest()
    report = {"source_commit": commit(ROOT), "build_sha256": build, "runner": runner,
              "concurrency": CONCURRENCY, "smoke": args.smoke, "reference_runner": args.reference_runner,
              "quantile_method": "nearest rank", "trials": [], "passed": False}
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with TemporaryDirectory(prefix="alchemy-paradox-reference-", dir=args.scratch) as folder:
            for index in range(1 if args.smoke else TRIALS):
                observations = {}
                report["trials"].append(observations)
                asyncio.run(trial(Path(folder), index, observations, build, args.smoke))
        report["passed"] = all(observation["passed"] for observation in report["trials"])
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    assert report["passed"], output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--output", type=Path, default=Path("dist/par-3-qualification.json"))
    parser.add_argument("--reference-runner", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    main(parser.parse_args())
