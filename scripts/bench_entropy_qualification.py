"""Measure cold indexing and warm MCP impact on the Entropy qualification tree."""

import argparse
import asyncio
from hashlib import file_digest, sha256
import json
from math import ceil
import os
from pathlib import Path
import resource
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from entropy_scale_fixture import FILE_COUNT, MODULES_PER_GROUP, OFFSETS, REVISION, TOTAL_BYTES
from entropy_scale_fixture import contents, filename, module, targets, write_tree
from qualification_runner import runner_configuration
from test_entropy import MODERN, ROOT, TOOLS, call, cli, initialize_tools, start_probe
from test_m4_compat import commit


EXE = ROOT / "target/release/entropy"
COLD_RUNS = 30
WARM_QUERIES = 100
FIXTURE_SHA256 = "94ad1c756b371374387b0bc8fec548421651b385b014e947d45fd604ff901666"
CACHE_POLICY = "fsync each source once, request POSIX_FADV_DONTNEED before every cold trial, fresh sealed store"
CHANGE_FILES = (0, FILE_COUNT - 1)


def elapsed_ms(start):
    return (perf_counter_ns() - start) / 1_000_000


def cold_worker(state, source):
    started = perf_counter_ns()
    result = subprocess.run([EXE, "snapshot", state, "lab", "base", source],
                            capture_output=True, timeout=45)
    elapsed = elapsed_ms(started)
    assert result.returncode == 0 and not result.stderr, result
    assert json.loads(result.stdout) == {"index_id": "base", "coverage": "complete", "exclusions": []}
    print(json.dumps({"elapsed_ms": elapsed, "peak_rss_kib": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss}))


def cool_source(source):
    for number in range(FILE_COUNT):
        with (source / filename(number)).open("rb") as file:
            os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def cold_trial(work, source):
    cool_source(source)
    with TemporaryDirectory(prefix="cold-", dir=work) as tmp:
        cwd = Path(tmp)
        state = cwd / "state"
        observed = subprocess.run([sys.executable, __file__, "--cold-worker", state, source],
                                  check=True, capture_output=True, timeout=55)
        return json.loads(observed.stdout), cli(EXE, cwd, "inspect", state, "lab", "base")


def check_snapshot(snapshot):
    module_count = FILE_COUNT * 2
    modules = {value for entry in snapshot["sources"].values()
               for value in [entry["module"], *entry.get("additional_modules", [])]}
    assert modules == {module(member) for member in range(module_count)}
    assert len(snapshot["sources"]) == FILE_COUNT
    assert not snapshot["unresolved"] and not snapshot["exclusions"]
    expected = {(module(member), module(target)) for member in range(module_count) for target in targets(member)}
    assert len(snapshot["edges"]) == len(expected) == module_count * len(OFFSETS)
    assert {(edge["from"], edge["to"]) for edge in snapshot["edges"]} == expected
    return {"files": len(snapshot["sources"]), "modules": len(modules), "edges": len(expected)}


def prepare_diffs(source, work, state, samples):
    cli(EXE, work, "snapshot", state, "lab", "base", source)
    for case, number in enumerate(CHANGE_FILES):
        changed = source / filename(number)
        raw = contents(number, changed=True)
        changed.write_bytes(raw)
        cli(EXE, work, "snapshot", state, "lab", f"head{case}", source)
        cli(EXE, work, "diff", state, "lab", f"edit{case}", "base", f"head{case}")
        changed.write_bytes(contents(number))
        samples.append({"diff_id": f"edit{case}", "changed_path": filename(number),
                        "modified_source_sha256": sha256(raw).hexdigest()})


async def warm_trials(work, state, query_count, timings):
    async with start_probe([EXE, "stdio", state, "lab"], work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        for number in range(4):
            await call(wire, meta, number + 4, "entropy_impact", {"diff_id": f"edit{number % 2}"})
        for trial in range(query_count):
            case = trial % len(CHANGE_FILES)
            diff_id = f"edit{case}"
            started = perf_counter_ns()
            result = await call(wire, meta, trial + 8, "entropy_impact", {"diff_id": diff_id})
            elapsed = elapsed_ms(started)
            assert result["coverage"] == "complete" and not result["truncated"] and not result["unresolved_edges"]
            artifact = cli(EXE, work, "report", state, "lab", result["report_id"])
            assert artifact["input_ids"] == [diff_id]
            payload = artifact["payload"]
            first = CHANGE_FILES[case] * 2
            changed = {module(first), module(first + 1)}
            group = first // MODULES_PER_GROUP * MODULES_PER_GROUP
            affected = {module(item) for item in range(group, group + MODULES_PER_GROUP)} - changed
            assert set(payload["changed"]) == changed and set(payload["affected"]) == affected
            assert not payload["suggested_scenarios"] and payload["coverage"] == "complete"
            timings.append({"diff_id": diff_id, "elapsed_ms": elapsed, "affected_nodes": len(affected),
                            "report_id": result["report_id"]})
        assert await wire.finish() == (b"", b"")


def percentile(samples, percentile_rank):
    return sorted(samples)[ceil(len(samples) * percentile_rank / 100) - 1]


def main(args):
    config = runner_configuration()
    config["storage"] = json.loads(subprocess.check_output(
        ["findmnt", "--json", "--output", "SOURCE,FSTYPE", "--target", args.scratch]))["filesystems"]
    if args.reference_runner:
        assert not args.smoke and len(config["cpu_affinity"]) == 4, config
        assert config["cgroup_limits_bytes"] == {"memory.max": 8 * 1024**3, "memory.swap.max": 0}, config

    with EXE.open("rb") as exe:
        binary = file_digest(exe, "sha256").hexdigest()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "source_commit": commit(ROOT), "build_sha256": binary, "runner": config,
        "reference_runner": args.reference_runner, "smoke": args.smoke, "cache_policy": CACHE_POLICY,
        "quantile_method": "nearest rank", "warmup_requests": 4,
        "fixture_revision": REVISION, "fixture_bytes": TOTAL_BYTES, "cold_trials": [],
        "warm_queries": [], "diffs": [], "passed": False,
    }
    try:
        with TemporaryDirectory(prefix="alchemy-entropy-scale-", dir=args.scratch) as folder:
            work = Path(folder)
            source = work / "source"
            report["fixture_sha256"] = write_tree(source)
            assert report["fixture_sha256"] == FIXTURE_SHA256, report["fixture_sha256"]
            sealed_digest = None
            for _ in range(1 if args.smoke else COLD_RUNS):
                observation, snapshot = cold_trial(work, source)
                report["cold_trials"].append(observation)
                current = sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                if sealed_digest is None:
                    report["fixture_shape"] = check_snapshot(snapshot)
                    report["snapshot_sha256"] = sealed_digest = current
                assert current == sealed_digest
            state = work / "state"
            prepare_diffs(source, work, state, report["diffs"])
            asyncio.run(warm_trials(work, state, 6 if args.smoke else WARM_QUERIES, report["warm_queries"]))
        report["cold_p95_ms"] = percentile([row["elapsed_ms"] for row in report["cold_trials"]], 95)
        report["cold_peak_rss_kib"] = max(row["peak_rss_kib"] for row in report["cold_trials"])
        report["warm_p95_ms"] = percentile([row["elapsed_ms"] for row in report["warm_queries"]], 95)
        report["passed"] = (report["cold_p95_ms"] <= 15_000 and report["cold_peak_rss_kib"] <= 1024**2
                            and report["warm_p95_ms"] <= 250)
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(f"Entropy cold p95 {report['cold_p95_ms']:.1f} ms, peak {report['cold_peak_rss_kib']} KiB, "
          f"warm p95 {report['warm_p95_ms']:.1f} ms")
    assert report["passed"], output


if __name__ == "__main__":
    if sys.argv[1:2] == ["--cold-worker"]:
        cold_worker(*sys.argv[2:])
        raise SystemExit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--output", type=Path, default=Path("dist/ent-3-performance.json"))
    parser.add_argument("--smoke", action="store_true", help="Index the full fixture once, with six warm queries")
    parser.add_argument("--reference-runner", action="store_true")
    main(parser.parse_args())
