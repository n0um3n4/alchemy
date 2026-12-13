"""Rehearse a Synapse database outage and rollback in the disposable lab."""

import argparse
import asyncio
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from disposable_postgres import prepared_postgres, running_postgres
from package_candidates import MANIFEST, check_package, checksum, package_manifest
from test_m4_compat import commit
from test_synapse import (EXECUTABLE, INPUTS, LEGACY, MODERN, PROJECT, ROOT, SUBMISSION, TOOLS,
                          call, check_tool_failure, initialize_tools, poll, read_result, start_probe)
from test_synapse_leases import hold, install_barrier, snapshot, until, waiting, worker


SCOPE = "synapse_outage"
OUTAGE_SECONDS = 60
EXPECTED = [{"role": "count", "value": 2}, {"role": "discrepancy", "value": 1}]
MIGRATIONS = ("leases.sql", "effects.sql", "diagnostics.sql")


def command(executable, mode, cluster):
    return [executable, mode, cluster.socket, SCOPE, "actor", "--effects", *INPUTS]


def ledger(cluster):
    rows = cluster.sql("""
        SELECT request_key, run_id, state, lease_generation, COALESCE(artifact_id, '')
        FROM synapse_runs WHERE workspace_id = :'scope' ORDER BY request_key;
        """, variables=(("scope", SCOPE),), read_only=True)
    return {key: {"run_id": run, "state": state, "generation": int(generation), "artifact_id": artifact}
            for key, run, state, generation, artifact in (row.split("|") for row in rows.splitlines())}


def dispatch(cluster, run):
    rows = cluster.sql("""
        SELECT d.operation_key, d.resolved, count(e.delivery_key)
        FROM synapse_dispatches AS d LEFT JOIN synapse_synthetic_effects AS e USING (operation_key)
        WHERE d.run_id = :'run' GROUP BY d.operation_key, d.resolved;
        """, variables=(("run", run),), read_only=True)
    key, resolved, effects = rows.split("|")
    return {"operation_key": key, "resolved": resolved == "t", "effect_count": int(effects)}


async def baseline_run(cluster, cwd, baseline, request):
    async with start_probe(command(baseline, "stdio", cluster), cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        accepted = await call(wire, meta, 4, "synapse_submit", request)
        status = await poll(wire, meta, accepted["run_id"])
        assert status["state"] == "succeeded" and status["attempt_count"] == 4
        assert await wire.finish() == (b"", b"")
    original = read_result(baseline, cluster, cwd, SCOPE, accepted["run_id"])
    assert original["result"] == EXPECTED
    return accepted["run_id"], original


async def cut_database(executable, cluster, database, cwd, requests, accepted, report):
    install_barrier(cluster, "after_dispatch")
    async with start_probe(command(executable, "stdio-queue", cluster), cwd) as frontend:
        meta = await initialize_tools(frontend, MODERN, TOOLS)
        async with worker(cluster, cwd, SCOPE, capabilities=("--effects",), executable=executable) as original:
            async with hold(cluster):
                for number, args in enumerate(requests, 4):
                    result = await call(frontend, meta, number, "synapse_submit", args)
                    accepted[args["request_key"]] = result["run_id"]
                await until(lambda: waiting(cluster), 5)
                run = accepted["in_flight"]
                checkpoint = snapshot(cluster, run)
                assert checkpoint["state"] == "running" and checkpoint["generation"] == 1
                assert ["1", "running", "1"] in checkpoint["steps"]
                before = dispatch(cluster, run)
                assert before["effect_count"] == 1 and not before["resolved"]
                report["before_outage"] = {"accepted": ledger(cluster), "checkpoint": checkpoint,
                                           "dispatch": before}
                database.close()
                stopped = monotonic()
                assert not (cluster.socket / ".s.PGSQL.5432").exists()
                rejected = {**SUBMISSION, "request_key": "during_outage"}
                response = await frontend.request(10, "tools/call", {
                    **meta, "name": "synapse_submit", "arguments": rejected,
                })
                assert "result" in response, response
                correlation = await check_tool_failure(frontend, response, "busy", "backoff")
                report["admission_during_outage"] = {"request_key": rejected["request_key"], "code": "busy",
                                                     "correlation_id": correlation}
                if original.process.returncode is None:
                    original.process.kill()
                    await asyncio.wait_for(original.process.wait(), 5)
        assert await frontend.finish() == (b"", b"")
    await asyncio.sleep(max(0, OUTAGE_SECONDS - (monotonic() - stopped)))
    return stopped


def drained(cluster, expected):
    current = ledger(cluster)
    if len(current) == expected and all(row["state"] == "succeeded" for row in current.values()):
        return current
    return None


async def recover(executable, cluster, cwd, accepted, report):
    restored = monotonic()
    inspected = ledger(cluster)
    assert {key: row["run_id"] for key, row in inspected.items()} == accepted
    run = accepted["in_flight"]
    expired = cluster.sql("""
        SELECT lease_expires_at < clock_timestamp() FROM synapse_runs WHERE run_id = :'run';
        """, variables=(("run", run),), read_only=True)
    assert expired == "t" and inspected["in_flight"]["generation"] == 1
    assert dispatch(cluster, run) == report["before_outage"]["dispatch"]
    cluster.sql("DROP TRIGGER synapse_hold_phase ON synapse_tasks; DROP FUNCTION synapse_hold_phase();")
    async with worker(cluster, cwd, SCOPE, capabilities=("--effects",), executable=executable):
        complete = await until(lambda: drained(cluster, len(accepted)), 300)
    recovered = dispatch(cluster, run)
    assert recovered == {**report["before_outage"]["dispatch"], "resolved": True}
    assert complete["in_flight"]["generation"] == 2
    assert all(row["generation"] == 1 for key, row in complete.items() if key != "in_flight")
    assert {key: row["run_id"] for key, row in complete.items()} == accepted
    duplicates = cluster.sql("""
        SELECT count(*) FROM synapse_runs r
        WHERE r.workspace_id = :'scope' AND
            (SELECT count(*) FROM synapse_events e WHERE e.run_id = r.run_id AND kind = 'succeeded') <> 1;
        """, variables=(("scope", SCOPE),), read_only=True)
    assert duplicates == "0"
    elapsed = round((monotonic() - restored) * 1000)
    assert elapsed <= 300_000
    report["recovery"] = {"restored_ledger": inspected, "reclaimed": complete["in_flight"],
                          "dispatch": recovered, "drain_ms": elapsed}
    return complete


async def rollback(cluster, cwd, baseline, requests, complete):
    started = monotonic()
    versions = []
    for version in (MODERN, LEGACY):
        async with start_probe(command(baseline, "stdio-queue", cluster), cwd) as frontend:
            meta = await initialize_tools(frontend, version, TOOLS)
            for index, args in enumerate(requests):
                row = complete[args["request_key"]]
                replay = await call(frontend, meta, 4 + 2 * index, "synapse_submit", args)
                assert replay == {"run_id": row["run_id"], "state": "succeeded"}
                status = await call(frontend, meta, 5 + 2 * index, "synapse_status", {"run_id": row["run_id"]})
                assert status["state"] == "succeeded" and status["artifact_id"] == row["artifact_id"]
            assert await frontend.finish() == (b"", b"")
        versions.append(version)
    results = {key: read_result(baseline, cluster, cwd, SCOPE, row["run_id"]) for key, row in complete.items()}
    for key, output in results.items():
        assert output["result"] == EXPECTED
        assert output["artifact"]["artifact_id"] == complete[key]["artifact_id"]
    assert ledger(cluster) == complete
    elapsed = round((monotonic() - started) * 1000)
    assert elapsed <= 600_000
    return {"elapsed_ms": elapsed, "protocols": versions, "reconciled_keys": list(complete), "results": results}


def candidate(cwd, packages, report):
    if packages is None:
        report["source_commits"]["candidate"] = report["harness_commit"]
        return EXECUTABLE, PROJECT / "priv"

    manifest = package_manifest(packages)
    installed = cwd / "synapse-candidate"
    check_package(packages, manifest, "synapse", installed)
    report["source_commits"]["candidate"] = manifest["source_commit"]
    report["manifest_sha256"] = checksum(packages / MANIFEST)
    report["archive_sha256"] = manifest["packages"]["synapse"]["sha256"]
    return installed / "bin/synapse", installed / "priv"


async def main(beta, packages, output):
    prior = beta / "elixir/synapse"
    baseline = prior / "synapse"
    report = {"source_commits": {"baseline": commit(beta)}, "harness_commit": commit(ROOT), "passed": False}
    output.parent.mkdir(parents=True, exist_ok=True)
    old = {**SUBMISSION, "request_key": "preexisting"}
    requests = [
        {**SUBMISSION, "profile": "inventory_deduplicated", "request_key": "in_flight"},
        *({**SUBMISSION, "request_key": f"queued_{index}"} for index in range(3)),
    ]
    try:
        with prepared_postgres() as (cluster, data, log), ExitStack() as database, TemporaryDirectory(
                prefix="alchemy-synapse-outage-") as directory:
            cwd = Path(directory)
            executable, migrations = candidate(cwd, packages, report)
            report["build_sha256"] = {"candidate": checksum(executable), "baseline": checksum(baseline)}
            database.enter_context(running_postgres(cluster, data, log))
            schema = (prior / "priv/submissions.sql").read_bytes()
            cluster.sql(schema.decode())
            report["baseline_schema_sha256"] = sha256(schema).hexdigest()
            report["postgresql"] = cluster.sql("SHOW server_version;", read_only=True)
            old_id, original = await baseline_run(cluster, cwd, baseline, old)
            report["migration_sha256"] = {}
            for name in MIGRATIONS:
                migration = (migrations / name).read_bytes()
                cluster.sql(migration.decode())
                report["migration_sha256"][name] = sha256(migration).hexdigest()
            accepted = {old["request_key"]: old_id}
            stopped = await cut_database(executable, cluster, database, cwd, requests, accepted, report)
            report["outage_ms"] = round((monotonic() - stopped) * 1000)
            assert report["outage_ms"] >= 60_000
            database.enter_context(running_postgres(cluster, data, log))
            complete = await recover(executable, cluster, cwd, accepted, report)
            report["rollback"] = await rollback(cluster, cwd, baseline, [old, *requests], complete)
            assert report["rollback"]["results"]["preexisting"] == original
        report["passed"] = True
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print("Synapse recovered the expired lease, preserved one effect and reconciled all five keys on the beta")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--beta-root", type=Path, required=True)
    parser.add_argument("--packages", type=Path, help="directory of the verified candidate archives")
    parser.add_argument("--output", type=Path, default=Path("dist/syn-3-outage.json"))
    args = parser.parse_args()
    asyncio.run(main(args.beta_root.resolve(), args.packages, args.output))
