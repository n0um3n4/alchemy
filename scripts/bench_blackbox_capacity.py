"""Measure the sealed Blackbox index using a file and reader workload with known rows."""

import argparse
import asyncio
from hashlib import file_digest, sha256
import json
from math import ceil
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns

from qualification_runner import runner_configuration
from test_blackbox import EXECUTABLE, ROOT
from test_m4_compat import commit
from test_m3_pressure import child_pids

ALIASES = tuple(f"application_{n:02d}" for n in range(10))
BYTES = 256 * 1024**2
RECORDS = 200_000
PAGE = 40
READERS = 8
RATE = 40
SECONDS = 300
MARKER = "synthetic_capacity_body_marker"
START_NS = 1_700_000_000_000_000_000


def record(index):
    trace = f"{index:032x}"
    span = f"{index:016x}"
    event = str(START_NS + index * 1_000)
    service = ALIASES[(index - 1) % len(ALIASES)]
    marker = {"stringValue": MARKER}
    if index % 2:
        observed = str(int(event) + 300)
        row = {"traceId": trace, "spanId": span, "timeUnixNano": event, "observedTimeUnixNano": observed,
               "severityNumber": 9, "body": marker}
        document = {"resourceLogs": [{"scopeLogs": [{"logRecords": [row]}]}]}
        normalized = {"kind": "log", "event_ns": event, "observed_ns": observed, "severity": 9}
    else:
        ended = str(int(event) + 500)
        row = {"traceId": trace, "spanId": span, "startTimeUnixNano": event, "endTimeUnixNano": ended,
               "attributes": [{"key": "body", "value": marker}]}
        document = {"resourceSpans": [{"scopeSpans": [{"spans": [row]}]}]}
        normalized = {"kind": "span", "parent_span_id": None, "event_ns": event, "end_ns": ended}
    return ({"service_alias": service, "otlp": document},
            {**normalized, "service_alias": service, "trace_id": trace, "span_id": span, "ordinal": index})


def fixture(output, count, total):
    digest = sha256()
    per_row, remainder = divmod(total, count)
    with output.open("xb") as file:
        for index in range(1, count + 1):
            document, _ = record(index)
            data = json.dumps(document, separators=(",", ":")).encode()
            size = per_row + int(index <= remainder)
            padding = b"A" * (size - len(data) - 1)
            line = data.replace(MARKER.encode(), MARKER.encode() + padding) + b"\n"
            assert len(line) == size
            file.write(line)
            digest.update(line)
        file.flush()
        os.fsync(file.fileno())
    assert output.stat().st_size == total
    return digest.hexdigest()


def rss(pid):
    resident = 0
    try:
        children = child_pids(pid)
    except (FileNotFoundError, ProcessLookupError):
        children = set()
    for process in {pid} | children:
        try:
            for line in Path(f"/proc/{process}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    resident += int(line.split()[1])
                    break
        except (FileNotFoundError, ProcessLookupError):
            continue
    return resident


def disk_bytes(state):
    total = 0
    for path in state.glob("*"):
        try:
            total += path.stat().st_size
        except FileNotFoundError:
            continue
    return total


async def ingest(state, source, expected, count, total):
    state.mkdir(mode=0o700)
    with source.open("rb") as file:
        os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    started = monotonic()
    process = await asyncio.create_subprocess_exec(
        EXECUTABLE, "import-otlp-index", state, "lab", "capacity", source, *ALIASES,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    task = asyncio.create_task(process.communicate())
    high_water = 0
    temp_bytes = 0
    try:
        while not task.done():
            assert monotonic() - started <= 92, "import did not respect its deadline"
            high_water = max(high_water, rss(process.pid))
            temp_bytes = max(temp_bytes, disk_bytes(state))
            await asyncio.sleep(0.025)
        stdout, stderr = await task
    finally:
        if process.returncode is None:
            process.kill()
            await task
    elapsed = monotonic() - started
    assert process.returncode == 0 and not stderr and MARKER.encode() not in stdout, (stdout, stderr)
    result = json.loads(stdout)
    assert result == {
        "source_id": "capacity", "source_sha256": expected, "input_bytes": total,
        "normalizer": "otlp_frames_v1", "observations": count, "indexed_records": count, "deduplicated_records": 0,
        "services": [{"service_alias": name, "records": count // len(ALIASES)} for name in ALIASES],
    }
    assert {path.name for path in state.iterdir()} == {"blackbox.sqlite", "otlp_lab.sqlite"}
    with (state / "otlp_lab.sqlite").open("rb") as sealed:
        assert MARKER.encode() not in sealed.read()
    return {"elapsed_seconds": elapsed, "peak_rss_kib": high_water,
            "peak_index_bytes": max(temp_bytes, disk_bytes(state)), "summary": result}


async def read_page(reader, cursor):
    start = perf_counter_ns()
    reader.stdin.write(cursor.encode() + b"\n")
    await reader.stdin.drain()
    raw = await asyncio.wait_for(reader.stdout.readline(), 3)
    elapsed = (perf_counter_ns() - start) / 1_000_000
    assert raw.endswith(b"\n") and MARKER.encode() not in raw
    return json.loads(raw), elapsed


async def timed_reads(state, digest, count, seconds, samples):
    async def read():
        return await asyncio.create_subprocess_exec(
            EXECUTABLE, "otlp-index-reader", state, "lab", "capacity",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )

    readers = await asyncio.gather(*(read() for _ in range(READERS)))
    tasks = []
    try:
        initial = await asyncio.gather(*(read_page(reader, "") for reader in readers))
        assert all(page == initial[0][0] for page, _ in initial)
        cursor = initial[0][0]["next_cursor"]
        following, _ = await read_page(readers[0], cursor)
        assert [row["ordinal"] for row in following["records"]] == list(range(41, 81))
        invalid, _ = await read_page(readers[0], "f" * 64 + ".40")
        assert invalid == {"code": "unavailable_reference"}

        started = monotonic() + 0.1
        requests = RATE * seconds // READERS

        async def workload(slot, reader):
            for index in range(requests):
                sample = index * READERS + slot
                expected_start = started + sample / RATE
                await asyncio.sleep(max(0, expected_start - monotonic()))
                ordinal = (sample * 12_031) % (count - PAGE)
                cursor = "" if ordinal == 0 else f"{digest}.{ordinal}"
                page, elapsed = await read_page(reader, cursor)
                expected = [record(number)[1] for number in range(ordinal + 1, ordinal + PAGE + 1)]
                assert page == {"source_id": "capacity", "records": expected,
                                "next_cursor": f"{digest}.{ordinal + PAGE}"}, (ordinal, page)
                samples.append({"ordinal": ordinal, "elapsed_ms": elapsed, "reader": slot})

        tasks = [asyncio.create_task(workload(slot, reader)) for slot, reader in enumerate(readers)]
        jobs = asyncio.gather(*tasks)
        peak = 0
        while not jobs.done():
            peak = max(peak, sum(rss(reader.pid) for reader in readers))
            await asyncio.sleep(0.1)
        await jobs
        return {"requests": len(samples), "elapsed_seconds": monotonic() - started, "peak_rss_kib": peak}
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for reader in readers:
            reader.stdin.close()
        exits = await asyncio.gather(*(asyncio.wait_for(reader.communicate(), 5) for reader in readers))
        assert all(exit == (b"", b"") and reader.returncode == 0 for reader, exit in zip(readers, exits, strict=True))


def rejected(cwd, source, aliases):
    state = cwd / f"rejected-{source.stem}"
    state.mkdir(mode=0o700)
    result = subprocess.run([EXECUTABLE, "import-otlp-index", state, "lab", "bad", source, *aliases],
                            capture_output=True, timeout=15)
    assert result.returncode == 1 and not result.stdout
    assert json.loads(result.stderr) == {"code": "invalid_input"}
    assert {path.name for path in state.iterdir()} == {"blackbox.sqlite"}
    return {"input_bytes": source.stat().st_size, "code": "invalid_input", "staging_removed": True}


def controls(work, report):
    oversized = work / "oversized.jsonl"
    with oversized.open("wb") as file:
        file.truncate(512 * 1024**2 + 1)
    report["oversized"] = rejected(work, oversized, ALIASES)
    unknown = work / "unknown.jsonl"
    unknown.write_text(json.dumps(record(1)[0]) + "\n", encoding="utf8")
    report["unregistered"] = rejected(work, unknown, ["unrelated"])
    deep = work / "deep.jsonl"
    deep.write_bytes(b'{"service_alias":"application_00","otlp":' + b"[" * 33 + b"0" + b"]" * 33 + b"}\n")
    report["deep_frame"] = rejected(work, deep, ALIASES)


def main(args):
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    runner = runner_configuration()
    runner["storage"] = json.loads(subprocess.check_output(
        ["findmnt", "--json", "--output", "SOURCE,FSTYPE", "--target", args.scratch]))["filesystems"]
    if args.reference_runner:
        assert not args.smoke and len(runner["cpu_affinity"]) == 4, runner
        assert runner["cgroup_limits_bytes"] == {"memory.max": 8 * 1024**3, "memory.swap.max": 0}, runner
    with EXECUTABLE.open("rb") as image:
        build = file_digest(image, "sha256").hexdigest()
    count, total = (400, 512 * 1024) if args.smoke else (RECORDS, BYTES)
    report = {
        "source_commit": commit(ROOT), "build_sha256": build, "runner": runner, "smoke": args.smoke,
        "reference_runner": args.reference_runner, "records": count, "source_bytes": total,
        "cold_policy": "fresh store, fsync of source, POSIX_FADV_DONTNEED before each trial",
        "trial_count": 1 if args.smoke else 3, "cold": [], "queries": [], "passed": False,
    }
    try:
        with TemporaryDirectory(prefix="alchemy-blackbox-capacity-", dir=args.scratch) as folder:
            work = Path(folder)
            source = work / "source.jsonl"
            report["source_sha256"] = fixture(source, count, total)
            for trial in range(report["trial_count"]):
                with TemporaryDirectory(prefix="cold-", dir=work) as tmp:
                    state = Path(tmp) / "state"
                    observation = asyncio.run(ingest(state, source, report["source_sha256"], count, total))
                    report["cold"].append(observation)
                    print(trial + 1, "cold seconds", observation["elapsed_seconds"], flush=True)
                    if trial + 1 == report["trial_count"]:
                        seconds = 1 if args.smoke else SECONDS
                        report["readers"] = asyncio.run(timed_reads(
                            state, report["source_sha256"], count, seconds, report["queries"],
                        ))
            controls(work, report)
        latency = sorted(query["elapsed_ms"] for query in report["queries"])
        report["reader_p95_ms"] = latency[ceil(0.95 * len(latency)) - 1]
        report["passed"] = (len(latency) == seconds * RATE and report["reader_p95_ms"] < 250
                            and report["readers"]["peak_rss_kib"] < 1024**2
                            and all(row["elapsed_seconds"] <= 60 and row["peak_rss_kib"] < 1024**2
                                    and row["peak_index_bytes"] < 2 * 1024**3 for row in report["cold"]))
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(f"Blackbox verified {len(latency)} pages at {report['reader_p95_ms']:.1f} ms p95", flush=True)
    assert report["passed"], output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--output", type=Path, default=Path("dist/bbx-3-capacity.json"))
    parser.add_argument("--reference-runner", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    main(parser.parse_args())
