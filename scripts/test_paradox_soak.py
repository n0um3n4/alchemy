"""Soak the four-slot Paradox stdio process and restart an interrupted publication."""

import argparse
import asyncio
from collections import Counter
from contextlib import closing
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import random
import select
import signal
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns

from bench_paradox_qualification import (EXE, MODERN, ROOT, SEED, TOOLS, durable_results, initialize_tools,
                                        load, overlap, register, reservation, start_probe, wave)
from qualification_runner import runner_configuration
from test_ack_limits import resident_peak
from test_m4_compat import commit
from test_paradox import call


TARGET = 7_200
MAX_BLOCKS_PER_STORE = 250
SLOTS = 4
CALLS_PER_BLOCK = 20
CANCELS_PER_BLOCK = 2


def local_counts(directory):
    with closing(sqlite3.connect((directory / "artifacts.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        return {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                for name in ("verdicts", "verdict_analyses", "verdict_timings")}


async def cancellation_wave(wire, meta, first, cancelled, retained):
    pending = {}
    for number, (source, expected) in enumerate([*cancelled, *retained], first):
        identifier = source["artifact_id"]
        if number >= first + CANCELS_PER_BLOCK:
            pending[number] = (identifier, expected, source["payload"]["model"], perf_counter_ns())
        await wire.send({"id": number, "method": "tools/call", "params": {
            **meta, "name": "paradox_check", "arguments": {"history_id": identifier},
        }})
    # These two inputs exhaust the default search budget when allowed to finish.
    await asyncio.sleep(0.004)
    for number in range(first, first + CANCELS_PER_BLOCK):
        await wire.send({"method": "notifications/cancelled", "params": {**meta, "requestId": number}})

    answers = []
    for _ in retained:
        frame = await wire.receive()
        assert frame["id"] in pending, frame
        identifier, expected, model, started = pending.pop(frame["id"])
        result = frame["result"]
        observed = result["structuredContent"]
        assert not result["isError"], observed
        answers.append({
            "history_id": identifier, "model": model, "expected": expected, "observed": observed,
            "correct": (observed["verdict"], observed["reason"]) == expected,
            "elapsed_ms": (perf_counter_ns() - started) / 1_000_000,
        })
    return answers


async def drain_slots(wire, meta, number, state, verdict):
    """Hold all four read probes so an overloaded fifth proves live capacity."""
    started = monotonic()
    deadline = started + 1
    refused = 0
    bursts = 0
    while monotonic() < deadline:
        pending = set(range(number, number + SLOTS + 1))
        with closing(sqlite3.connect(state / "artifacts.sqlite", timeout=0.1)) as guard:
            try:
                guard.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise
                continue
            for request in sorted(pending):
                await wire.send({"id": request, "method": "tools/call", "params": {
                    **meta, "name": "paradox_explain", "arguments": {"verdict_id": verdict},
                }})
            first = await asyncio.wait_for(wire.receive(), max(0.001, deadline - monotonic()))
            assert first["result"]["isError"], first
            guard.rollback()
        answers = [first, *[await wire.receive() for _ in range(SLOTS)]]
        assert {reply["id"] for reply in answers} == pending
        failures = {}
        for reply in answers:
            body = reply["result"]["structuredContent"]
            if reply["result"]["isError"]:
                assert (body["code"], body["retry"]) == ("busy", "backoff"), body
                failures[body["correlation_id"]] = body
            else:
                assert body["verdict_id"] == verdict, body
        diagnostics = [await wire.diagnostic() for _ in failures]
        assert {body["correlation_id"]: body for body in diagnostics} == failures
        bursts += 1
        refused += len(failures) - 1
        if len(failures) == 1:
            return {"elapsed_ms": (monotonic() - started) * 1_000, "transient_busy": refused,
                    "overload_controls": bursts}
        number += SLOTS + 1
        await asyncio.sleep(0.004)
    raise AssertionError(f"Checker admission stayed full after cancellation ({refused} refused probes)")


async def segment(work, duration_left, build, sequence, smoke):
    rng = random.Random(SEED + sequence)
    plan = [generate(number, rng) for generate in (reservation, register, overlap) for number in range(2)]
    cancelled = [overlap(number, rng) for number in (100, 102)]
    with TemporaryDirectory(prefix=f"segment-{sequence}-", dir=work) as tmp:
        cwd = Path(tmp)
        state = cwd / "store"
        load(cwd, state, [*plan, *cancelled])
        results = []
        drains = []
        async with start_probe([EXE, "stdio", state, "lab"], cwd) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            started = monotonic()
            blocks = 0
            while blocks < MAX_BLOCKS_PER_STORE and (smoke or not blocks or monotonic() - started < duration_left):
                first = 10 + blocks * CALLS_PER_BLOCK
                for slot in range(4):
                    base = (blocks + slot) % len(plan)
                    cases = [plan[(base + index) % len(plan)] for index in range(SLOTS)]
                    answers = await wave(wire, meta, cases, first + slot * SLOTS)
                    wrong = [answer for answer in answers if not answer["correct"]]
                    assert not wrong, {"segment": sequence, "block": blocks, "wave": slot, "unexpected": wrong}
                    results.extend(answers)
                results.extend(await cancellation_wave(wire, meta, first + 16, cancelled, plan[:2]))
                assert all(sample["correct"] for sample in results[-CANCELS_PER_BLOCK:]), results[-CANCELS_PER_BLOCK:]
                drains.append(await drain_slots(wire, meta, 100_000 + blocks * 2_048, state,
                                               results[-1]["observed"]["verdict_id"]))
                wire.events.clear()
                blocks += 1
            elapsed = monotonic() - started
            memory = resident_peak(wire.process.pid)
            assert await wire.finish() == (b"", b"") and wire.process.returncode == 0

        durable_results(state, plan, results, build)
        assert all(sample["durable"] for sample in results), results[-18:]
        counts = local_counts(state)
        assert set(counts.values()) == {len(results)}
        assert len(results) + blocks * CANCELS_PER_BLOCK == blocks * CALLS_PER_BLOCK
        verdict_digest = sha256("".join(row["artifact_sha256"] for row in results).encode()).hexdigest()
        return {"seconds": elapsed, "calls": blocks * CALLS_PER_BLOCK, "cancelled": blocks * CANCELS_PER_BLOCK,
                "uncancelled": len(results), "peak_rss_kib": memory, "stored_rows": counts,
                "cancellation_drains": drains, "verdict_sha256": verdict_digest,
                "verdicts": dict(Counter(row["observed"]["verdict"] for row in results))}


async def recovered(cwd, state):
    async with start_probe([EXE, "stdio", state, "lab"], cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        result = await call(wire, meta, 4, "paradox_check", {"history_id": "history_reservation_0"})
        assert result["reason"] == "duplicate_effect" and result["verdict"] == "violated"
        assert await wire.finish() == (b"", b"")
        return result


def publication_restart(work):
    with TemporaryDirectory(prefix="paradox-publication-", dir=work) as tmp:
        cwd = Path(tmp)
        state = cwd / "store"
        load(cwd, state, [reservation(0, random.Random(SEED))])
        command = [
            "cargo", "test", "--locked", "--offline", "--release", "-p", "paradox",
            "qualification::pause_before_verdict_commit", "--", "--ignored", "--exact", "--nocapture",
        ]
        process = subprocess.Popen(
            command, cwd=ROOT, env={**os.environ, "ALCHEMY_PARADOX_RESTART_STATE": str(state)},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        seen = bytearray()
        deadline = monotonic() + 30
        try:
            while b"verdict_transaction_staged" not in seen:
                remaining = deadline - monotonic()
                assert remaining > 0 and select.select([process.stdout], [], [], remaining)[0], seen
                part = os.read(process.stdout.fileno(), 4096)
                assert part, seen
                seen.extend(part)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=5)

        assert b"verdict_transaction_staged" in seen
        stopped = local_counts(state)
        assert stopped == {"verdicts": 0, "verdict_analyses": 0, "verdict_timings": 0}
        retry = asyncio.run(recovered(cwd, state))
        final = local_counts(state)
        assert final == {"verdicts": 1, "verdict_analyses": 1, "verdict_timings": 1}
        return {"before_commit": "observed three staged writes", "after_kill": stopped, "retry": retry, "after_retry": final}


def main(args):
    source = commit(ROOT)
    with EXE.open("rb") as binary:
        digest = file_digest(binary, "sha256").hexdigest()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "source_commit": source, "build_sha256": digest, "runner": runner_configuration(),
        "target_seconds": 0 if args.smoke else TARGET, "segments": [], "passed": False,
    }
    try:
        with TemporaryDirectory(prefix="alchemy-paradox-soak-", dir=args.scratch) as tmp:
            work = Path(tmp)
            report["restart"] = publication_restart(work)
            elapsed = 0
            while not report["segments"] or elapsed < report["target_seconds"]:
                detail = asyncio.run(segment(work, report["target_seconds"] - elapsed, digest,
                                             len(report["segments"]), args.smoke))
                elapsed += detail["seconds"]
                report["segments"].append(detail)
                report["elapsed_seconds"] = elapsed
                print(f"Paradox verified {detail['calls']} calls after {elapsed:.1f} seconds", flush=True)
                output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
        total = sum(item["calls"] for item in report["segments"])
        cancelled = sum(item["cancelled"] for item in report["segments"])
        report["passed"] = 10 * cancelled == total and elapsed >= report["target_seconds"]
    except (AssertionError, RuntimeError, TimeoutError, sqlite3.Error) as failure:
        report["failure"] = {"kind": type(failure).__name__, "detail": str(failure)[:4096]}
        raise
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    assert report["passed"], output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--output", type=Path, default=Path("dist/par-3-soak.json"))
    parser.add_argument("--smoke", action="store_true")
    main(parser.parse_args())
