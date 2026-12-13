"""Exercise ACKcident cancellation and ownership transfer against a private lab."""

import argparse
import asyncio
from contextlib import asynccontextmanager, closing
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from disposable_postgres import ADMIN, SERVER_ENV, disposable_postgres
from test_ackcident import LAB, TOOLS, binary, counts, denied, finished, success
from check_stdio import MODERN, initialize_tools, start_probe


ARGS = {"scenario": "no_fault", "variant": "naive", "seed": 12}
PHASES = {"admitted": "running", "running": "reconciling", "reconciling": "completed"}


def decision(state, run_id):
    with closing(sqlite3.connect(state / "runs.sqlite")) as connection:
        return connection.execute(
            "SELECT state, ended_at, failure_code FROM runs WHERE run_id = ?", (run_id,),
        ).fetchone()


async def until(predicate):
    deadline = monotonic() + 6
    while monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.020)
    raise AssertionError("The isolated lab did not reach the requested checkpoint")


def audit(cluster):
    return cluster.sql("""
        SELECT d.run_id, d.attempts, d.acknowledged::integer, count(e.attempt)
        FROM ackcident_lab.deliveries d LEFT JOIN ackcident_lab.effects e USING (run_id)
        GROUP BY d.run_id ORDER BY d.run_id;
    """, read_only=True)


def connection_count(cluster):
    return cluster.sql("""
        SELECT count(*) FROM pg_stat_activity WHERE usename IN ('ackcident_worker', 'ackcident_observer');
    """, read_only=True)


@asynccontextmanager
async def hold_effect_writes(cluster):
    psql = await asyncio.create_subprocess_exec(
        cluster.binaries / "psql", "-XAtwq", "-U", ADMIN, "-h", cluster.socket, "-d", "postgres",
        "-v", "ON_ERROR_STOP=1", env=SERVER_ENV, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        psql.stdin.write(b"BEGIN; LOCK TABLE ackcident_lab.effects; SELECT 'held';\n")
        await psql.stdin.drain()
        assert await asyncio.wait_for(psql.stdout.readline(), 5) == b"held\n"
        yield
    finally:
        if psql.returncode is None:
            await asyncio.wait_for(psql.communicate(b"ROLLBACK;\n"), 5)


def writer_waiting(cluster):
    return cluster.sql("""
        SELECT EXISTS(SELECT 1 FROM pg_stat_activity
                      WHERE usename = 'ackcident_worker' AND wait_event_type = 'Lock');
    """, read_only=True) == "t"


def launch(executable, state, cluster, port=None, *, worker=LAB / "ackcident_lab"):
    command = [executable, "stdio", state, "lab", "--lab", worker, cluster.socket]
    return command if port is None else [*command, "--rabbitmq", str(port)]


async def crash_at_phase(executable, work, cluster, phase):
    state = work / phase
    request = {**ARGS, "request_key": f"stop_{phase}"}
    command = launch(executable, state, cluster)
    async with start_probe(command, work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        with closing(sqlite3.connect(state / "runs.sqlite")) as connection:
            connection.executescript(f"""
                CREATE TRIGGER freeze_test_phase BEFORE UPDATE OF state ON runs
                WHEN OLD.state = '{phase}' AND NEW.state = '{PHASES[phase]}'
                BEGIN SELECT RAISE(IGNORE); END;
            """)
        run = await success(wire, meta, 4, "ackcident_run", request)
        assert await asyncio.wait_for(wire.process.stderr.readline(), 10) == b"ackcident_run_reconciliation_failed\n"
        assert decision(state, run["run_id"]) == (phase, None, None)
        wire.process.kill()
        await wire.process.wait()
    with closing(sqlite3.connect(state / "runs.sqlite")) as connection:
        connection.execute("DROP TRIGGER freeze_test_phase")
    physical_rows = audit(cluster)
    async with start_probe(command, work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        recovered = await success(wire, meta, 4, "ackcident_run", request)
        assert recovered == {"run_id": run["run_id"], "state": "failed"}
        cancelled = await success(wire, meta, 5, "ackcident_cancel", {"run_id": run["run_id"]})
        assert cancelled == recovered
        assert await wire.finish() == (b"", b"")
    recovered = decision(state, run["run_id"])
    assert recovered[0] == "failed" and recovered[1] is not None and recovered[2] == "needs_review"
    assert audit(cluster) == physical_rows
    return {"phase": phase, "recovered_as": recovered[0], "failure_code": recovered[2]}


async def lose_live_worker(executable, work, cluster, port=None, *, visible=None):
    state = work / "live"
    command = launch(executable, state, cluster, port)
    backend = "otp" if port is None else "rabbitmq"
    async with hold_effect_writes(cluster):
        async with start_probe(command, work) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            run = await success(wire, meta, 4, "ackcident_run", {
                **ARGS, "backend": backend, "request_key": "lost_worker",
            })
            await until(lambda: writer_waiting(cluster))
            if visible:
                await until(visible)
            wire.process.kill()
            await wire.process.wait()
            await until(lambda: connection_count(cluster) == "0")
    async with start_probe(command, work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        status = await success(wire, meta, 4, "ackcident_status", {"run_id": run["run_id"]})
        assert status == {"run_id": run["run_id"], "state": "failed", "attempt_count": 0}
        assert await wire.finish() == (b"", b"")
    assert f"{run['run_id']}|1|0|0" in audit(cluster).splitlines()
    return {"run_id": run["run_id"], "phase": "running",
            "writer_connections_after_loss": 0, "recovered_as": "failed"}


async def contention_during_work(executable, work, cluster):
    state = work / "contended_journal"
    async with start_probe(launch(executable, state, cluster), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        async with hold_effect_writes(cluster):
            admitted = await success(wire, meta, 4, "ackcident_run", {**ARGS, "request_key": "contended_journal"})
            run_id = admitted["run_id"]
            await until(lambda: writer_waiting(cluster))
            with closing(sqlite3.connect(state / "runs.sqlite")) as lock:
                lock.execute("BEGIN EXCLUSIVE")
                for request in (5, 6):
                    await denied(wire, meta, request, {"run_id": run_id}, "busy", "backoff",
                                 tool="ackcident_status")
                lock.rollback()
        _, result = await asyncio.wait_for(finished(wire, meta, 6, run_id), 8)
        assert result["state"] == "completed" and result["attempt_count"] == 1, result
        ledger = counts(cluster, run_id)
        assert ledger == {"deliveries": 1, "attempts": 1, "acknowledgements": 1, "effects": 1}
        assert await wire.finish() == (b"", b"")
    return {"busy_polls": 2, "completed": True, "ledger": ledger}


async def cancel_before_commit(executable, work, cluster):
    state = work / "cancelled"
    async with start_probe(launch(executable, state, cluster), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        async with hold_effect_writes(cluster):
            run = await success(wire, meta, 4, "ackcident_run", {**ARGS, "request_key": "cancel_during_commit"})
            await until(lambda: writer_waiting(cluster))
            await success(wire, meta, 5, "ackcident_cancel", {"run_id": run["run_id"]})
            _, status = await asyncio.wait_for(finished(wire, meta, 5, run["run_id"]), 8)
            assert status["state"] == "cancelled"
        assert await wire.finish() == (b"", b"")
    assert f"{run['run_id']}|1|0|0" in audit(cluster).splitlines()
    return status


async def cancel_at_publication(executable, work, cluster):
    state = work / "publication"
    async with start_probe(launch(executable, state, cluster), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        with closing(sqlite3.connect(state / "artifacts.sqlite")) as guard, guard:
            guard.execute("BEGIN IMMEDIATE")
            run = await success(wire, meta, 4, "ackcident_run", {**ARGS, "request_key": "cancel_during_publication"})
            await until(lambda: decision(state, run["run_id"])[0] == "reconciling")
            await success(wire, meta, 5, "ackcident_cancel", {"run_id": run["run_id"]})
        _, status = await asyncio.wait_for(finished(wire, meta, 5, run["run_id"]), 8)
        assert status["state"] == "cancelled" and status["attempt_count"] == 1
        assert await wire.finish() == (b"", b"")
    assert f"{run['run_id']}|1|1|1" in audit(cluster).splitlines()
    return status


def check_journal_versions(executable, work):
    prior = work / "prior_schema"
    prior.mkdir(mode=0o700)
    journal = prior / "runs.sqlite"
    with closing(sqlite3.connect(journal)) as connection, connection:
        connection.execute("""
            CREATE TABLE runs (workspace TEXT, run_id TEXT, request_key TEXT, fingerprint BLOB,
                              state TEXT, attempt_count INT, history_id TEXT, trace_id TEXT,
                              ended_at INT, PRIMARY KEY (workspace, run_id)) STRICT
            """)
        connection.execute(
            "INSERT INTO runs VALUES ('lab', 'legacy', 'legacy_key', ?, 'completed', 1, 'history_0', 'trace_0', 1)",
            (b"A" * 32,),
        )
    command = [executable, "status", prior, "lab", '{"run_id":"legacy"}']
    status = subprocess.run(command, capture_output=True, check=True, timeout=5)
    assert json.loads(status.stdout) == {
        "run_id": "legacy", "state": "completed", "attempt_count": 1,
        "history_id": "history_0", "trace_id": "trace_0",
    }
    with closing(sqlite3.connect(journal)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (3,)
        connection.execute("DROP TABLE reduction_trials")
        connection.execute("DROP TABLE reductions")
        connection.execute("DROP TABLE run_diagnostics")
        connection.execute("PRAGMA user_version = 1")
        connection.execute("UPDATE runs SET state = 'cancelled', cancel_requested = 1, failure_code = 'cancelled'")
        connection.execute("INSERT INTO run_recipes VALUES ('lab', 'legacy', X'7b7d')")
        connection.commit()
    upgraded = subprocess.run(command, capture_output=True, check=True, timeout=5)
    assert json.loads(upgraded.stdout)["state"] == "cancelled"
    with closing(sqlite3.connect(journal)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (3,)
        assert connection.execute("SELECT cancel_requested, failure_code FROM runs").fetchone() == (1, "cancelled")
        assert connection.execute("SELECT recipe FROM run_recipes").fetchone() == (b"{}",)
        connection.execute("PRAGMA user_version = 99")
    before = journal.read_bytes()
    future = subprocess.run(command, capture_output=True, timeout=5)
    assert future.returncode == 1 and not future.stdout
    assert json.loads(future.stderr)["code"] == "unsupported_schema"
    assert journal.read_bytes() == before
    return {"legacy_schema_read": True, "schema_one_migrated": True, "future_schema": "unsupported_schema"}


async def main(output):
    executable = binary()
    with disposable_postgres() as cluster, TemporaryDirectory(prefix="alchemy-ack-control-") as name:
        work = Path(name)
        cluster.sql((LAB / "priv/lab.sql").read_text(encoding="utf8"))
        interrupted = [await crash_at_phase(executable, work, cluster, phase) for phase in PHASES]
        report = {
            "recovered_phases": interrupted,
            "live_worker": await lose_live_worker(executable, work, cluster),
            "contention_during_work": await contention_during_work(executable, work, cluster),
            "cancelled_before_commit": await cancel_before_commit(executable, work, cluster),
            "cancelled_at_publication": await cancel_at_publication(executable, work, cluster),
            "journal_versions": check_journal_versions(executable, work),
        }
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print("ACK-2: controller takeover and cancellation preserved owned terminal records")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    asyncio.run(main(parser.parse_args().output))
