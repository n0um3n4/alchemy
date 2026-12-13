"""Saturate four Entropy requests with sealed graph and mixed-language workloads."""

import argparse
import asyncio
from hashlib import file_digest
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns

from bench_entropy_qualification import CHANGE_FILES, EXE, FIXTURE_SHA256, prepare_diffs
from entropy_scale_fixture import module, write_tree
from qualification_runner import runner_configuration
from test_ack_limits import resident_peak
from test_entropy import MODERN, ROOT, TOOLS, call, cli, initialize_tools, start_probe
from test_m4_compat import commit


TARGET_SECONDS = 60 * 60
CONCURRENCY = 4


def request(meta, number, tool, arguments):
    return {"id": number, "method": "tools/call", "params": {**meta, "name": tool, "arguments": arguments}}


async def saturation(wire, meta):
    frames = [{"jsonrpc": "2.0", **request(meta, number, "entropy_index", {"snapshot_id": "base"})}
              for number in range(10, 22)]
    await wire.write(b"".join(json.dumps(frame).encode() + b"\n" for frame in frames))
    responses = [await wire.receive() for _ in frames]
    assert {response["id"] for response in responses} == set(range(10, 22))
    accepted = 0
    rejected = 0
    for response in responses:
        result = response["result"]
        if result["isError"]:
            assert result["structuredContent"]["code"] == "busy"
            rejected += 1
        else:
            assert result["structuredContent"] == {"index_id": "base", "coverage": "complete", "exclusions": []}
            accepted += 1
    assert {(await wire.diagnostic())["code"] for _ in range(rejected)} == {"busy"}
    assert (accepted, rejected) == (CONCURRENCY, 8)
    return {"accepted": accepted, "refused_busy": rejected, "excess_queued": 0}


def rust_sources(work, state):
    for variant, value in (("rust_base", 1), ("rust_head", 2)):
        tree = work / variant / "src"
        tree.mkdir(parents=True)
        (tree / "store.rs").write_text(f"pub fn read() -> i32 {{ {value} }}\n", encoding="utf8")
        (tree / "worker.rs").write_text("pub fn run() -> i32 { crate::store::read() }\n", encoding="utf8")
        cli(EXE, work, "snapshot", state, "lab", variant, tree.parent)
    cli(EXE, work, "diff", state, "lab", "rust_edit", "rust_base", "rust_head")


def cancel_traversal(state):
    before = set((state / "lab").glob("report_*.data"))
    result = subprocess.run(
        ["cargo", "test", "--locked", "--offline", "--release", "-p", "entropy",
         "fuzz_workload::cancel_large_traversal", "--", "--ignored", "--exact", "--nocapture"],
        cwd=ROOT, env={**os.environ, "ALCHEMY_ENTROPY_CANCEL_STATE": str(state)},
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0 and "1 passed" in result.stdout, (result.stdout, result.stderr)
    observations, = [json.loads(line[line.index("{"):]) for line in result.stdout.splitlines()
                     if "callback_poll" in line]
    assert observations["cancel_delay_ms"] <= 2_000 and observations["callback_poll"] == 80
    assert set((state / "lab").glob("report_*.data")) == before
    return observations


async def mixed_wave(wire, meta, number, index, anchor):
    case = index % len(CHANGE_FILES)
    diff = "rust_edit" if index % 3 == 2 else f"edit{case}"
    first = CHANGE_FILES[case] * 2
    consumer = module(first - 1 if case else first + 2)
    inputs = [
        ("entropy_impact", {"diff_id": diff}, {"coverage": "complete", "truncated": False}),
        ("entropy_index", {"snapshot_id": "base"}, {"index_id": "base", "coverage": "complete"}),
        ("entropy_index", {"snapshot_id": f"head{case}"}, {"index_id": f"head{case}", "coverage": "complete"}),
        ("entropy_explain", {"report_id": anchor[case], "module": consumer}, {"status": "path_found"}),
    ]
    pending = {}
    for offset, (tool, arguments, expected) in enumerate(inputs):
        identifier = number + offset
        pending[identifier] = (tool, expected, perf_counter_ns())
        await wire.send(request(meta, identifier, tool, arguments))
    observed = {}
    for _ in inputs:
        frame = await wire.receive()
        tool, expected, started = pending.pop(frame["id"])
        elapsed = (perf_counter_ns() - started) / 1_000_000
        result = frame["result"]
        assert not result["isError"], frame
        payload = result["structuredContent"]
        assert {key: payload[key] for key in expected} == expected, payload
        if tool == "entropy_impact":
            observed["diff_id"] = diff
            observed["report_id"] = payload["report_id"]
        observed.setdefault("latency_ms", []).append(elapsed)
    wire.events.clear()
    return observed


async def exercise(work, state, seconds, report):
    async with start_probe([EXE, "stdio", state, "lab"], work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        anchor = [(await call(wire, meta, 4 + case, "entropy_impact", {"diff_id": f"edit{case}"}))["report_id"]
                  for case in range(len(CHANGE_FILES))]
        report["admission"] = await saturation(wire, meta)
        started = monotonic()
        next_log = 60
        index = 0
        while not index or monotonic() - started < seconds:
            result = await mixed_wave(wire, meta, 30 + index * CONCURRENCY, index, anchor)
            result["peak_rss_kib"] = resident_peak(wire.process.pid)
            report["waves"].append(result)
            index += 1
            elapsed = monotonic() - started
            if elapsed >= next_log:
                print(f"Entropy has completed {index} four-call waves in {elapsed:.0f} seconds", flush=True)
                next_log += 60
        report["elapsed_seconds"] = monotonic() - started
        assert await wire.finish() == (b"", b"") and wire.process.returncode == 0
    expected = {row["report_id"] for row in report["waves"]} | set(anchor)
    assert len(expected) == len(report["waves"]) + len(anchor)
    directory = state / "lab"
    assert {path.stem.removeprefix("report_") for path in directory.glob("report_*.data")} == expected
    assert not list(directory.glob(".publishing"))
    report["sealed_reports"] = len(expected)
    report["published_after_stop"] = 0
    report["peak_rss_kib"] = max(row["peak_rss_kib"] for row in report["waves"])


def main(args):
    with EXE.open("rb") as binary:
        digest = file_digest(binary, "sha256").hexdigest()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "source_commit": commit(ROOT), "binary_sha256": digest, "runner": runner_configuration(),
        "target_seconds": args.seconds, "waves": [], "passed": False,
    }
    try:
        with TemporaryDirectory(prefix="alchemy-entropy-soak-", dir=args.scratch) as tmp:
            work = Path(tmp)
            source = work / "source"
            report["fixture_sha256"] = write_tree(source)
            assert report["fixture_sha256"] == FIXTURE_SHA256
            state = work / "state"
            prepare_diffs(source, work, state, [])
            rust_sources(work, state)
            report["cancellation"] = cancel_traversal(state)
            asyncio.run(exercise(work, state, args.seconds, report))
        report["passed"] = report["peak_rss_kib"] <= 1024**2 and report["elapsed_seconds"] >= args.seconds
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(f"Entropy completed {len(report['waves'])} waves in {report['elapsed_seconds']:.2f} seconds")
    assert report["passed"], output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=TARGET_SECONDS)
    parser.add_argument("--scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--output", type=Path, default=Path("dist/ent-3-soak.json"))
    main(parser.parse_args())
