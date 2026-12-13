"""Detect a faulty rule in a synthetic canary and recover the prior Blackbox case."""

import argparse
import asyncio
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from test_blackbox import EXECUTABLE, LEGACY, MODERN, ROOT, TOOLS, call, initialize_tools, start_probe
from test_m4_compat import commit


BETA = "a7b17a507e112633ceae30c480a4f33b238fb5619860eaef6bb8541e12838e59"
FAULT_REVISION = "duplicate_commit_rollback_fault_v1"
STATE_FILE = "blackbox.sqlite"
WORKSPACE = "rollback_lab"


def checksum(path):
    with path.open("rb") as opened:
        return file_digest(opened, "sha256").hexdigest()


def fixture(case, repeated):
    return {
        "schema_version": 1, "artifact_id": case, "run_id": f"run_{case}",
        "kind": "failure_trace", "producer": "ackcident",
        "payload": {"events": [
            {"seq": 1, "event": "committed", "operation_id": "order_a", "attempt": 1},
            {"seq": 2, "event": "committed", "operation_id": "order_a" if repeated else "order_b",
             "attempt": 2},
        ]},
    }


def build_fault(destination):
    destination.mkdir()
    files = subprocess.check_output(["git", "archive", "HEAD", "elixir", "contracts"], cwd=ROOT)
    subprocess.run(["tar", "-xf", "-", "-C", destination], input=files, check=True, timeout=20)
    project = destination / "elixir/blackbox"
    rule = project / "lib/alchemy/blackbox/trace_snapshot.ex"
    clean = rule.read_text(encoding="utf8")
    correct_grouping = 'Enum.group_by(& &1["operation_id"])'
    normal_revision = '@default "duplicate_commit_v1"'
    assert clean.count(correct_grouping) == clean.count(normal_revision) == 1
    faulty = clean.replace(correct_grouping, "Enum.group_by(fn _ -> :one_order end)").replace(
        normal_revision, f'@default "{FAULT_REVISION}"',
    )
    rule.write_text(faulty, encoding="utf8")
    shutil.copytree(ROOT / "elixir/blackbox/deps", project / "deps")
    tools = destination / "rebar"
    tools.mkdir(mode=0o700)
    environment = {**os.environ, "REBAR_GLOBAL_CONFIG_DIR": str(tools), "REBAR_CACHE_DIR": str(tools / "cache")}
    for args in (["compile", "--warnings-as-errors"], ["escript.build"]):
        built = subprocess.run(["mix", *args], cwd=project, env=environment, capture_output=True, timeout=120)
        if built.returncode:
            diagnostics = (built.stderr + built.stdout).decode(errors="replace")[-2048:]
            raise RuntimeError(f"Disposable rule build failed during {args[0]}\n{diagnostics}")
    return project / "blackbox", {"clean_rule_sha256": sha256(clean.encode()).hexdigest(),
                                  "faulty_rule_sha256": checksum(rule)}


def cli(executable, cwd, *args):
    result = subprocess.run([executable, *args], cwd=cwd, check=True, capture_output=True, timeout=10)
    assert not result.stderr, result.stderr
    return result.stdout


def ingest(executable, work, state, cases):
    state.mkdir(mode=0o700)
    return {
        case: json.loads(cli(executable, work, "import-trace", state, WORKSPACE, path))
        for case, path in cases.items()
    }


def inventory(state):
    database = state / STATE_FILE
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as table:
        assert table.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        rows = table.execute("SELECT id, kind, source_id, digest, bytes FROM records "
                             "WHERE workspace = ? ORDER BY id", (WORKSPACE,)).fetchall()
    for _, _, _, digest, payload in rows:
        assert sha256(payload).hexdigest() == digest.lower()
    return [{"id": key, "kind": kind, "source_id": source, "sha256": digest.lower()}
            for key, kind, source, digest, _ in rows]


async def inspect(wire, executable, work, state, version, cases):
    meta = await initialize_tools(wire, version, TOOLS)
    request = 4
    observations = {}
    for case in cases:
        summary = await call(wire, meta, request, "blackbox_investigate", {"source_id": case})
        request += 1
        artifact = cli(executable, work, "report", state, WORKSPACE, summary["report_id"])
        envelope = json.loads(artifact)
        manifest = json.loads(cli(executable, work, "trace-manifest", state, WORKSPACE, case))
        assert summary["report_id"] == envelope["artifact_id"] and envelope["input_ids"] == [case]
        assert summary["finding_count"] == len(envelope["payload"]["findings"]) and not summary["gap_count"]
        resolved = []
        for finding in envelope["payload"]["findings"]:
            for ref in finding["evidence"]:
                resolved.append(await call(wire, meta, request, "blackbox_evidence", {
                    "report_id": summary["report_id"], **ref,
                }))
                request += 1
        observations[case] = {"envelope": envelope, "artifact_sha256": sha256(artifact).hexdigest(),
                              "manifest": manifest, "resolved": resolved}
    return observations


async def check(executable, work, state, version, cases):
    async with start_probe([executable, "stdio", state, WORKSPACE], work) as wire:
        observed = await inspect(wire, executable, work, state, version, cases)
        assert await wire.finish() == (b"", b"")
        return observed


async def read_previous(executable, work, state, version, cases, original):
    async with start_probe([executable, "stdio", state, WORKSPACE], work) as wire:
        meta = await initialize_tools(wire, version, TOOLS)
        recovered = {}
        for number, (case, path) in enumerate(cases.items(), 4):
            previous = original[case]
            identifier = previous["envelope"]["artifact_id"]
            artifact = cli(executable, work, "report", state, WORKSPACE, identifier)
            recovered[case] = sha256(artifact).hexdigest()
            assert recovered[case] == previous["artifact_sha256"]
            timeline = await call(wire, meta, number, "blackbox_timeline", {"report_id": identifier})
            expected = json.loads(path.read_bytes())["payload"]["events"]
            assert timeline == {"events": [{**row, "source_id": case, "ordering": "ordered", "uncertain": False}
                                           for row in expected]}
        assert await wire.finish() == (b"", b"")
        return recovered


async def rollout(work, executables, cases, report):
    baseline = work / "prior"
    verified = work / "verified"
    trial = work / "quarantined"
    for slot, state in (("prior", baseline), ("candidate", verified), ("fault", trial)):
        assert ingest(executables[slot], work, state, cases) == {
            case: {"source_id": case} for case in cases
        }
    async with start_probe([executables["prior"], "stdio", baseline, WORKSPACE], work) as prior:
        original = await inspect(prior, executables["prior"], work, baseline, MODERN, cases)
        before = inventory(baseline)
        candidate = await check(executables["candidate"], work, verified, MODERN, cases)
        report.update({"prior": original, "candidate": candidate})
        for case in cases:
            assert candidate[case]["envelope"]["payload"] == original[case]["envelope"]["payload"]
            assert candidate[case]["manifest"] == original[case]["manifest"]
        assert original["distinct_orders"]["resolved"] == []
        assert len(original["previous_case"]["resolved"]) == 2

        async with start_probe([executables["fault"], "stdio", trial, WORKSPACE], work) as canary:
            changed = await inspect(canary, executables["fault"], work, trial, MODERN, cases)
            report["canary"] = changed
            observed = changed["distinct_orders"]
            added = observed["envelope"]["payload"]["findings"]
            assert len(added) == 1 and added[0]["rule"] == "duplicate_commit"
            assert {event["operation_id"] for event in observed["resolved"]} == {"order_a", "order_b"}
            assert all(event["event"] == "committed" for event in observed["resolved"])
            assert changed["previous_case"]["envelope"]["payload"] == original["previous_case"]["envelope"]["payload"]
            for case, path in cases.items():
                assert changed[case]["manifest"]["rule_revision"] == FAULT_REVISION
                assert all(reports[case]["manifest"]["source_sha256"] == checksum(path)
                           for reports in (original, candidate, changed))
            started = monotonic()
            assert await canary.finish() == (b"", b"")
        assert await prior.finish() == (b"", b"")

    verified_recovery = {}
    for version in (MODERN, LEGACY):
        verified_recovery[version] = await read_previous(executables["prior"], work, baseline, version, cases, original)
    elapsed = round((monotonic() - started) * 1000)
    assert elapsed <= 600_000 and len(before) == 4 and inventory(baseline) == before
    report.update({
        "recovered": verified_recovery,
        "diff": {"added": added, "removed": [], "source_id": "distinct_orders"},
        "elapsed_ms": elapsed, "baseline_records": before, "quarantined_records": inventory(trial),
        "canary_stopped": True,
    })


def main(beta_root, output):
    baseline = beta_root.resolve()
    assert commit(baseline) == BETA
    report = {"source_commits": {"prior": BETA, "candidate": commit(ROOT)}, "passed": False}
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with TemporaryDirectory(prefix="alchemy-blackbox-rollback-") as temporary:
            work = Path(temporary)
            faulty, report["fault"] = build_fault(work / "fault-build")
            executables = {"prior": baseline / "elixir/blackbox/blackbox", "candidate": EXECUTABLE, "fault": faulty}
            report["build_sha256"] = {slot: checksum(executable) for slot, executable in executables.items()}
            cases = {}
            for case, repeated in (("previous_case", True), ("distinct_orders", False)):
                cases[case] = work / f"{case}.json"
                cases[case].write_text(json.dumps(fixture(case, repeated)) + "\n", encoding="utf8")
            asyncio.run(rollout(work, executables, cases, report))
        report["scratch_removed"] = not work.exists()
        assert report["scratch_removed"]
        report["passed"] = True
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(f"Blackbox caught the false finding and restored both cases in {report['elapsed_ms']} ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--beta-root", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=Path("dist/bbx-3-rollback.json"))
    options = parser.parse_args()
    main(options.beta_root, options.output)
