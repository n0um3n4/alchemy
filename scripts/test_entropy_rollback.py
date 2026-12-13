"""Screen a parser canary and rebuild the reference report using the pinned Entropy baseline."""

import argparse
import asyncio
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from bench_entropy_qualification import EXE, FIXTURE_SHA256, check_snapshot
from entropy_scale_fixture import contents, filename, module, write_tree
from test_entropy import MODERN, ROOT, TOOLS, call, check_oracle, cli, fixture, initialize_tools, start_probe
from test_m4_compat import commit


BASELINE = "3e35f8acf2dfa5e8a4cef6d8dc26dbc67dd7bb5d3c18605720f932643e1ac23c"
FAULT_REVISION = "entropy_static_rollback_fault_v1"


def checksum(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def faulty_build(work):
    destination = work / "bad-source"
    destination.mkdir()
    source = subprocess.check_output(["git", "archive", "HEAD"], cwd=ROOT)
    subprocess.run(["tar", "-xf", "-", "-C", destination], input=source, check=True, timeout=30)
    parser = destination / "servers/entropy/src/parser.rs"
    snapshot = destination / "servers/entropy/src/snapshot.rs"
    text = parser.read_text(encoding="utf8")
    match = '.filter(|node| call_name(*node, text) == Some("defmodule"))'
    assert text.count(match) == 1
    parser.write_text(text.replace(match, match + "\n        .take(1)", 1), encoding="utf8")
    revision = snapshot.read_text(encoding="utf8")
    marker = 'EXTRACTOR_REVISION: &str = "entropy_static_v3"'
    assert revision.count(marker) == 1
    snapshot.write_text(revision.replace(marker, f'EXTRACTOR_REVISION: &str = "{FAULT_REVISION}"', 1),
                        encoding="utf8")
    env = {**os.environ, "CARGO_TARGET_DIR": str(destination / "target")}
    result = subprocess.run(["cargo", "build", "--locked", "--offline", "--release", "-p", "entropy"],
                            cwd=destination, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr[-4096:]
    return destination / "target/release/entropy", checksum(parser)


def snapshots(executable, work, source, state):
    cli(executable, work, "snapshot", state, "lab", "base", source)
    snapshot = cli(executable, work, "inspect", state, "lab", "base")
    input_path = source / filename(0)
    input_path.write_bytes(contents(0, changed=True))
    try:
        cli(executable, work, "snapshot", state, "lab", "head", source)
    finally:
        input_path.write_bytes(contents(0))
    cli(executable, work, "diff", state, "lab", "edit", "base", "head")
    return snapshot


async def query(executable, work, state):
    async with start_probe([executable, "stdio", state, "lab"], work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        result = await call(wire, meta, 4, "entropy_impact", {"diff_id": "edit"})
        report = cli(executable, work, "report", state, "lab", result["report_id"])
        assert report["input_ids"] == ["edit"] and report["producer"] == "entropy"
        assert result["coverage"] == report["payload"]["coverage"]
        assert await wire.finish() == (b"", b"")
    return {"artifact_sha256": digest(report), "payload": report["payload"]}


def shadow(work, executables, report):
    grammar = work / "golden"
    fixture(grammar)
    snapshots_by_build = {}
    for name, exe in executables.items():
        state = work / ("golden_" + name)
        cli(exe, work, "snapshot", state, "lab", "golden", grammar)
        observed = cli(exe, work, "inspect", state, "lab", "golden")
        assert check_oracle(observed, grammar) == (40, 20)
        snapshots_by_build[name] = observed
    assert snapshots_by_build["prior"] == snapshots_by_build["candidate"]
    report["goldens"] = {"verified_edges": 40, "unresolved_references": 20,
                         "changed_results": [], "snapshot_sha256": digest(snapshots_by_build["prior"])}


def exercise(work, source, executables, fault, report):
    expected = {}
    for label, exe in executables.items():
        state = work / label
        before = snapshots(exe, work, source, state)
        details = asyncio.run(query(exe, work, state))
        expected[label] = {"shape": check_snapshot(before), "snapshot_sha256": digest(before), **details}
    reference = expected["prior"]
    screened = expected["candidate"]
    assert reference["snapshot_sha256"] == screened["snapshot_sha256"]
    assert reference["payload"] == screened["payload"]
    assert reference["payload"]["changed"] == [module(0), module(1)]
    assert reference["payload"]["affected"] == [module(number) for number in range(2, 100)]
    report["screening"] = expected

    state = work / "active"
    snapshot = snapshots(fault, work, source, state)
    wrong = asyncio.run(query(fault, work, state))
    assert snapshot["extractor_revision"] == FAULT_REVISION
    assert wrong["payload"]["changed"] == [module(0)] and wrong["payload"]["coverage"] == "partial"
    assert wrong["payload"]["unresolved_edges"] > 0
    started = monotonic()

    quarantine = work / "quarantined"
    state.rename(quarantine)
    assert not state.exists()
    restored = snapshots(executables["prior"], work, source, state)
    recovered = asyncio.run(query(executables["prior"], work, state))
    elapsed = round((monotonic() - started) * 1000)
    assert elapsed <= 600_000
    assert digest(restored) == reference["snapshot_sha256"] and recovered["payload"] == reference["payload"]
    report["rollback"] = {
        "elapsed_ms": elapsed, "restored_snapshot_sha256": digest(restored),
        "restored_report_sha256": recovered["artifact_sha256"], "recovered_diff_id": "edit",
        "quarantined_snapshot_sha256": digest(snapshot), "quarantined_report": wrong,
        "omitted_changed_module": module(1), "quarantined_index_preserved": (quarantine / "lab/snapshot_base.data").is_file(),
        "pending_publication": (state / "lab/.publishing").exists(),
    }


def main(baseline, scratch, output):
    assert commit(baseline) == BASELINE
    executables = {"prior": baseline / "target/release/entropy", "candidate": EXE}
    report = {
        "source_commits": {"prior": BASELINE, "candidate": commit(ROOT)},
        "build_sha256": {label: checksum(path) for label, path in executables.items()}, "passed": False,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with TemporaryDirectory(prefix="alchemy-entropy-rollback-", dir=scratch) as tmp:
            work = Path(tmp)
            bad, report["faulty_parser_sha256"] = faulty_build(work)
            report["build_sha256"]["fault_control"] = checksum(bad)
            shadow(work, executables, report)
            source = work / "reference"
            report["fixture_sha256"] = write_tree(source)
            assert report["fixture_sha256"] == FIXTURE_SHA256
            exercise(work, source, executables, bad, report)
        report["scratch_removed"] = not work.exists()
        assert report["scratch_removed"]
        report["passed"] = True
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(f"Entropy restored the pinned reference report in {report['rollback']['elapsed_ms']} ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-root", required=True, type=Path)
    parser.add_argument("--scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--output", type=Path, default=Path("dist/ent-3-rollback.json"))
    options = parser.parse_args()
    main(options.baseline_root.resolve(), options.scratch, options.output)
