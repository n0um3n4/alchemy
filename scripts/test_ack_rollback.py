"""Run an ACKcident canary and restore its journal with the previous verified package."""

import argparse
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from bench_ack_qualification import CONCURRENCY, independent_counts, measure_wave, runner_configuration, workload
from disposable_postgres import Cluster, disposable_postgres
from disposable_rabbitmq import disposable_rabbitmq, verify_namespace
from package_candidates import MANIFEST, check_package, checksum, package_manifest
from test_ack_control import decision, launch
from test_ack_soak import audit, interrupt, recovered, save
from test_ackcident import MODERN, ROOT, TOOLS, finished, initialize_tools, records, start_probe, success
from test_m4_compat import commit


BACKENDS = ("otp", "rabbitmq")
CANARY_TOTAL = 50


def package(directory, destination):
    manifest = package_manifest(directory)
    check_package(directory, manifest, "ackcident", destination)
    identity = {
        "source_commit": manifest["source_commit"],
        "manifest_sha256": checksum(directory / MANIFEST),
        "archive_sha256": manifest["packages"]["ackcident"]["sha256"],
        "controller_sha256": checksum(destination / "bin/ackcident"),
        "worker_sha256": checksum(destination / "libexec/ackcident_lab"),
        "schema_sha256": checksum(destination / "priv/lab.sql"),
    }
    return identity


def command(image, state, cluster, broker):
    return launch(image / "bin/ackcident", state, cluster, broker.port, worker=image / "libexec/ackcident_lab")


def saved_artifacts(state):
    path = (state / "artifacts.sqlite").as_uri()
    with closing(sqlite3.connect(path + "?mode=ro", uri=True)) as table:
        assert table.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        return {
            kind: dict(table.execute(f"SELECT artifact_id, lower(hex(digest)) FROM {kind} ORDER BY artifact_id"))
            for kind in ("histories", "failure_traces")
        }


async def run_cases(wire, meta, state, cases, number, report, stage, cluster):
    for backend, plan in cases.items():
        for first in range(0, len(plan), CONCURRENCY):
            group = plan[first:first + CONCURRENCY]
            tagged = [{**case, "key": f"{stage}_{backend}_{case['key']}"} for case in group]
            number, samples, active = await measure_wave(
                wire, meta, state, tagged, backend, number, backoffs=report["documented_backoffs"],
                retry_admission=True,
            )
            report["cases"].extend({**sample, "backend": backend, "group": stage} for sample in samples)
            failures = [sample for sample in samples
                        if sample["state"] != "completed" or sample["elapsed_ms"] > 30_000]
            if failures:
                durable = independent_counts(cluster)
                report["failed_wave"] = {
                    "backend": backend, "stage": stage, "wire": wire.events,
                    "observations": [{**sample, "journal": decision(state, sample["run_id"]),
                                      "database_counts": durable.get(sample["run_id"])} for sample in failures],
                }
                raise AssertionError(report["failed_wave"]["observations"])
            assert active <= CONCURRENCY
            wire.events.clear()
    return number


async def rehearse(work, cluster, broker, report, args):
    state = work / "state"
    candidate = work / "candidate"
    previous = work / "previous"
    canary = {backend: [*workload(3), next(case for case in workload(4) if case["seed"] == 3)]
              for backend in BACKENDS}
    async with start_probe(command(candidate, state, cluster, broker), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        number = await run_cases(wire, meta, state, canary, 10, report, "canary", cluster)
        assert len(report["cases"]) == CANARY_TOTAL
        audit({state: report["cases"]}, cluster, report)
        assert not broker.queues()
        report["canary_audit"] = report.pop("audit")
        if args.stage == "canary":
            assert await wire.finish() == (b"", b"")
            return

        playback = [row for row in report["cases"] if row["backend"] == "rabbitmq"][-1]
        status = await success(wire, meta, number + 1, "ackcident_status", {"run_id": playback["run_id"]})
        original_artifacts = saved_artifacts(state)
        report["withdrawn"] = await interrupt(wire, meta, state, cluster, broker, 3, number + 2)
        report["withdrawal_transcript"] = wire.events

    started = monotonic()
    async with start_probe(command(previous, state, cluster, broker), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        recovery = await recovered(wire, meta, state, cluster, broker, report["withdrawn"], started)
        assert saved_artifacts(state) == original_artifacts
        report["preserved_artifacts"] = original_artifacts
        restored = await success(wire, meta, 5, "ackcident_status", {"run_id": playback["run_id"]})
        assert restored == status
        report["restarts"].append(recovery)

        request = {"scenario": "no_fault", "variant": "idempotent", "seed": 0,
                   "backend": "otp", "request_key": "rollback_one_slot"}
        accepted = await success(wire, meta, 6, "ackcident_run", request)
        _, smoke = await finished(wire, meta, 6, accepted["run_id"])
        assert smoke["state"] == "completed"
        report["cases"].append({**request, **smoke, "group": "rollback_one_slot"})
        report["rollback_transcript"] = list(wire.events)

        assert await wire.finish() == (b"", b"")

    cases_by_journal = {state: list(report["cases"])}
    report["matrix_journal_runs"] = {}
    for backend in BACKENDS:
        journal = work / f"matrix_{backend}"
        plan = workload(args.per_cell)
        start = len(report["cases"])
        async with start_probe(command(previous, journal, cluster, broker), work) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            await run_cases(wire, meta, journal, {backend: plan}, 10, report, "previous", cluster)
            assert await wire.finish() == (b"", b"")
        retained = records(journal / "runs.sqlite", "runs")
        assert retained == len(plan)
        report["matrix_journal_runs"][backend] = retained
        cases_by_journal[journal] = report["cases"][start:]

    audit(cases_by_journal, cluster, report)
    assert not broker.queues()
    final_artifacts = saved_artifacts(state)
    for kind, entries in original_artifacts.items():
        assert all(final_artifacts[kind][key] == digest for key, digest in entries.items())
    report["remaining_broker_queues"] = 0


def run(args, work, cluster, broker):
    report = {"harness_commit": commit(ROOT), "stage": args.stage, "pool": args.pool,
              "runner": runner_configuration(), "passed": False, "cases": [], "restarts": [],
              "documented_backoffs": []}
    try:
        report["candidate"] = package(args.candidate_packages, work / "candidate")
        if args.stage == "rollback":
            first = json.loads(args.first_pool_report.read_bytes())
            assert first["stage"] == "canary" and first["passed"] and first["pool"] != args.pool
            assert first["candidate"] == report["candidate"] and len(first["cases"]) == CANARY_TOTAL
            report["first_pool"] = {"pool": first["pool"], "report_sha256": checksum(args.first_pool_report)}
            if checksum(args.previous_packages / MANIFEST) != args.previous_manifest_sha256:
                raise ValueError("The prior manifest does not match the attested digest")
            prior = package(args.previous_packages, work / "previous")
            assert prior["source_commit"] != report["candidate"]["source_commit"]
            report["previous"] = prior
            report["previous_trials_per_cell"] = args.per_cell
        cluster.sql((work / "candidate/priv/lab.sql").read_text(encoding="utf8"))
        asyncio.run(rehearse(work, cluster, broker, report, args))
        report["passed"] = True
    except (AssertionError, RuntimeError, TimeoutError, ValueError, subprocess.SubprocessError, sqlite3.Error) as failure:
        report["failure"] = {"kind": type(failure).__name__, "detail": str(failure)[:2048]}
        raise
    finally:
        save(args.output, report)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("canary", "rollback"))
    parser.add_argument("--pool", required=True)
    parser.add_argument("--candidate-packages", required=True, type=Path)
    parser.add_argument("--previous-packages", type=Path)
    parser.add_argument("--previous-manifest-sha256",
                        help="SHA-256 of the independently verified prior manifest")
    parser.add_argument("--first-pool-report", type=Path)
    parser.add_argument("--per-cell", type=int, choices=range(1, 126), default=125)
    parser.add_argument("--rabbitmq-root", required=True, type=Path)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--inside", nargs=4)
    args = parser.parse_args(argv)
    if args.output is None:
        args.output = Path(f"dist/ack-3-{args.stage}.json")
    if args.stage == "rollback":
        if not (args.previous_packages and args.first_pool_report and args.first_pool_report.is_file()):
            parser.error("rollback requires a prior package and a successful first-pool report")
        if not re.fullmatch("[a-f0-9]{64}", args.previous_manifest_sha256 or ""):
            parser.error("rollback requires --previous-manifest-sha256 with the verified lowercase SHA-256")
        manifest = args.previous_packages / MANIFEST
        if not manifest.is_file() or manifest.is_symlink() or checksum(manifest) != args.previous_manifest_sha256:
            parser.error("the prior manifest does not match the attested digest")
        for path in (args.output, args.output.with_suffix(".next")):
            if path.exists() and path.samefile(args.first_pool_report):
                parser.error("the rollback output would overwrite the first-pool report")
    return args


def main():
    args = parse_args()
    if args.inside:
        socket, outer, uid, gid = args.inside
        verify_namespace(int(outer))
        mapping = Path("/proc/self/uid_map").read_text().split()
        if os.getuid() == 0 and mapping[:2] == ["0", "0"]:
            assert int(uid) > 0 and int(gid) > 0
            os.setgroups([])
            os.setgid(int(gid))
            os.setuid(int(uid))
        binaries = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
        cluster = Cluster(binaries, Path(socket))
        with disposable_rabbitmq(args.rabbitmq_root, int(outer)) as broker, TemporaryDirectory(
                prefix="alchemy-ack-rollback-") as directory:
            run(args, Path(directory), cluster, broker)
        return

    args.output.parent.mkdir(parents=True, exist_ok=True)
    outer = Path("/proc/self/ns/net").stat().st_ino
    with disposable_postgres() as cluster:
        subprocess.run([*shlex.split(args.namespace), sys.executable, __file__, *sys.argv[1:],
                        "--inside", cluster.socket, str(outer), str(os.getuid()), str(os.getgid())],
                       check=True, timeout=1_200)
    print(f"ACKcident {args.stage} passed in {args.pool}. Evidence is in {args.output}.")


if __name__ == "__main__":
    main()
