"""Replay the four OTP requests from the 0853f4a withdrawal failure across a restart."""

import argparse
import asyncio
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from bench_ack_qualification import independent_counts
from disposable_postgres import disposable_postgres
from package_candidates import checksum
from test_ack_control import launch
from test_ack_rollback import package, run_cases, saved_artifacts
from test_ack_soak import audit, save
from test_ackcident import (LAB, MODERN, ROOT, TOOLS, binary, denied, initialize_tools,
                            records, start_probe, success)
from test_m4_compat import commit


# Preserve admission order. The overdue request was submitted first.
WAVE = [
    {"scenario": "worker_crash_after_commit", "variant": "naive", "seed": 15, "key": "case_4_15"},
    {"scenario": "no_fault", "variant": "naive", "seed": 98, "key": "case_0_98"},
    {"scenario": "worker_crash_after_ack", "variant": "idempotent", "seed": 42, "key": "case_7_42"},
    {"scenario": "worker_crash_after_ack", "variant": "naive", "seed": 48, "key": "case_6_48"},
]


@dataclass(frozen=True)
class Image:
    controller: Path
    worker: Path
    schema: Path
    identity: dict

    def command(self, state, cluster):
        return launch(self.controller, state, cluster, worker=self.worker)


def install(directory, destination):
    if directory is not None:
        identity = package(directory, destination)
        return Image(destination / "bin/ackcident", destination / "libexec/ackcident_lab",
                     destination / "priv/lab.sql", identity)
    executable, worker, schema = binary(), LAB / "ackcident_lab", LAB / "priv/lab.sql"
    return Image(executable, worker, schema, {
        "source_commit": commit(ROOT), "controller_sha256": checksum(executable),
        "worker_sha256": checksum(worker), "schema_sha256": checksum(schema),
    })


async def exercise(work, cluster, args, report):
    state = work / "state"
    before = install(args.before, work / "before")
    after = install(args.after, work / "after") if args.after else before
    report.update(before=before.identity, after=after.identity)
    if args.before:
        assert before.identity["source_commit"] != after.identity["source_commit"], "Expected distinct builds"
    cluster.sql(before.schema.read_text(encoding="utf8"))
    async with start_probe(before.command(state, cluster), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        # Retain the original "previous_otp_" request keys even on the candidate.
        await run_cases(wire, meta, state, {"otp": WAVE}, 10, report, "previous", cluster)
        assert await wire.finish() == (b"", b"")
    audit({state: report["cases"]}, cluster, report)
    report["before_audit"] = report.pop("audit")
    report["before_counts"] = independent_counts(cluster)
    report["before_artifacts"] = saved_artifacts(state)
    assert len(report["cases"]) == len(WAVE)

    async with start_probe(after.command(state, cluster), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        number = 4
        for case in report["cases"]:
            key = case["key"]
            request = {field: case[field] for field in ("scenario", "variant", "seed", "backend")}
            request["request_key"] = key
            result = await success(wire, meta, number, "ackcident_run", request)
            assert result == {"run_id": case["run_id"], "state": "completed"}
            status = await success(wire, meta, number + 1, "ackcident_status", {"run_id": result["run_id"]})
            fields = ("run_id", "state", "attempt_count", "history_id", "trace_id")
            assert status == {field: case[field] for field in fields}
            report["retries"][key] = status
            number += 2
            if case["seed"] == 15:
                await denied(wire, meta, number, {**request, "variant": "idempotent"}, "conflict", "reconcile")
                report["changed_input"] = "conflict"
                number += 1
        assert await wire.finish() == (b"", b"")

    assert report["changed_input"] == "conflict"
    assert records(state / "runs.sqlite", "runs") == len(report["retries"]) == len(WAVE)
    report["after_counts"] = independent_counts(cluster)
    report["after_artifacts"] = saved_artifacts(state)
    assert report["before_counts"] == report["after_counts"]
    assert report["before_artifacts"] == report["after_artifacts"]
    audit({state: report["cases"]}, cluster, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, help="verified packages before withdrawal")
    parser.add_argument("--after", type=Path, help="verified packages after withdrawal")
    parser.add_argument("--output", type=Path, default=Path("dist/ack-3-withdrawal-keys.json"))
    options = parser.parse_args()
    if not __debug__:
        parser.error("The withdrawal checks require Python assertions")
    if bool(options.before) != bool(options.after):
        parser.error("Supply both package directories or omit both for a source restart")
    options.output.parent.mkdir(parents=True, exist_ok=True)
    result = {"harness_commit": commit(ROOT), "passed": False, "cases": [], "restarts": [],
              "documented_backoffs": [], "retries": {}}
    try:
        with disposable_postgres() as database, TemporaryDirectory(prefix="alchemy-withdrawal-") as temp:
            asyncio.run(exercise(Path(temp), database, options, result))
        result["passed"] = True
    finally:
        save(options.output, result)
    print("ACKcident recovered all four keys and preserved the ledger, histories and traces")
