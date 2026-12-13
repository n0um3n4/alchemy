"""Stop three disposable Synapse workers at controlled PostgreSQL boundaries."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from disposable_postgres import ADMIN, SERVER_ENV, disposable_postgres
from test_synapse import (EXECUTABLE, INPUTS, MODERN, SUBMISSION, TOOLS, call,
                          initialize_tools, poll, prepare, read_result, start_probe)


LOCK = 701932
PHASES = {
    "before_dispatch": "NEW.task_index = 0 AND NEW.state = 'running'",
    "after_dispatch": "NEW.task_index = 1 AND NEW.state = 'succeeded'",
}


def install_barrier(cluster, phase):
    cluster.sql(f"""
        CREATE FUNCTION synapse_hold_phase() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF {PHASES[phase]} THEN PERFORM pg_advisory_xact_lock({LOCK}); END IF;
            RETURN NEW;
        END
        $$;
        CREATE TRIGGER synapse_hold_phase BEFORE UPDATE ON synapse_tasks
        FOR EACH ROW EXECUTE FUNCTION synapse_hold_phase();
    """)


@asynccontextmanager
async def hold(cluster):
    client = await asyncio.create_subprocess_exec(
        cluster.binaries / "psql", "-XAtwq", "-h", cluster.socket, "-U", ADMIN, "-d", "postgres",
        "-v", "ON_ERROR_STOP=1", env=SERVER_ENV, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        client.stdin.write(f"SELECT pg_advisory_lock({LOCK}); SELECT 'held';\n".encode())
        await client.stdin.drain()
        assert await asyncio.wait_for(client.stdout.readline(), 5) == b"\n"
        assert await asyncio.wait_for(client.stdout.readline(), 5) == b"held\n"
        yield
    finally:
        if client.returncode is None:
            await asyncio.wait_for(client.communicate(b"\\q\n"), 5)


async def until(test, timeout):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if result := test():
            return result
        await asyncio.sleep(0.035)
    raise AssertionError("The private scheduler did not reach the expected state")


def waiting(cluster):
    return cluster.sql("""
        SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE usename = 'synapse_worker'
          AND wait_event_type = 'Lock' AND wait_event = 'advisory');
    """, read_only=True) == "t"


def snapshot(cluster, run):
    variables = (("run", run),)
    state = cluster.sql("""
        SELECT state, lease_generation FROM synapse_runs WHERE run_id = :'run'
    """, variables=variables, read_only=True).split("|")
    steps = cluster.sql("""
        SELECT task_index, state, attempt_count FROM synapse_tasks WHERE run_id = :'run'
        ORDER BY task_index;
    """, variables=variables, read_only=True).splitlines()
    return {"state": state[0], "generation": int(state[1]), "steps": [item.split("|") for item in steps]}


@asynccontextmanager
async def worker(cluster, cwd, workspace, *, capabilities=(), executable=EXECUTABLE):
    command = [executable, "worker", cluster.socket, workspace, "actor", *capabilities, *INPUTS]
    async with start_probe(command, cwd) as wire:
        line = await asyncio.wait_for(wire.process.stdout.readline(), 8)
        assert line == b'{"worker":"ready"}\n', line
        yield wire
        if wire.process.returncode is None:
            assert await wire.finish() == (b"", b"")
            assert wire.process.returncode == 0


async def exercise(cwd, phase):
    with disposable_postgres() as cluster:
        prepare(cluster)
        workspace = f"lease_{phase}"
        frontend = [EXECUTABLE, "stdio-queue", cluster.socket, workspace, "actor", *INPUTS]
        async with start_probe(frontend, cwd) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            async with worker(cluster, cwd, workspace) as original:
                if phase in PHASES:
                    install_barrier(cluster, phase)
                    async with hold(cluster):
                        accepted = await call(wire, meta, 4, "synapse_submit", SUBMISSION)
                        run = accepted["run_id"]
                        await until(lambda: waiting(cluster), 6)
                        before = snapshot(cluster, run)
                        assert before["state"] == "running" and before["generation"] == 1, before
                        original.process.kill()
                        await original.process.wait()
                    cluster.sql("DROP TRIGGER synapse_hold_phase ON synapse_tasks; DROP FUNCTION synapse_hold_phase();")
                    expected_generation = 2
                else:
                    accepted = await call(wire, meta, 4, "synapse_submit", SUBMISSION)
                    run = accepted["run_id"]
                    result = await poll(wire, meta, run)
                    assert result["state"] == "succeeded"
                    before = snapshot(cluster, run)
                    original.process.kill()
                    await original.process.wait()
                    expected_generation = 1
            started = monotonic()
            async with worker(cluster, cwd, workspace), worker(cluster, cwd, workspace):
                await until(lambda: snapshot(cluster, run)["state"] == "succeeded", 22)
                recovered_ms = round((monotonic() - started) * 1000)
                after = snapshot(cluster, run)
                assert after["generation"] == expected_generation, (before, after)
                succeeded_earlier = {tuple(step) for step in before["steps"] if step[1] == "succeeded"}
                assert succeeded_earlier.issubset({tuple(step) for step in after["steps"]})
                if phase == "after_dispatch":
                    assert ["1", "running", "1"] in before["steps"]
                    assert ["1", "succeeded", "2"] in after["steps"]
                if phase == "before_dispatch":
                    assert before["steps"] == [["0", "ready", "0"]]
                    assert all(step[2] == "1" for step in after["steps"])
            events = cluster.sql("""
                SELECT kind, COALESCE(task_index::text, '') FROM synapse_events
                WHERE run_id = :'run' ORDER BY sequence_no;
            """, variables=(("run", run),), read_only=True).splitlines()
            assert events.count("succeeded|") == 1
            assert events.count("lease_reclaimed|") == expected_generation - 1
            assert read_result(EXECUTABLE, cluster, cwd, workspace, run)["result"] == [
                {"role": "count", "value": 2}, {"role": "discrepancy", "value": 1},
            ]
            assert await wire.finish() == (b"", b"")
        return {"phase": phase, "before": before, "after": after, "events": events, "recovered_ms": recovered_ms}


async def main():
    with TemporaryDirectory(prefix="alchemy-synapse-leases-") as directory:
        cwd = Path(directory).resolve()
        phases = [await exercise(cwd, phase) for phase in (*PHASES, "after_completion")]
    path = Path("dist/syn-2-leases.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"phases": phases}, indent=2) + "\n", encoding="utf8")
    print("Synapse: three worker processes recovered pre-dispatch and in-flight work and preserved completed steps")


if __name__ == "__main__":
    asyncio.run(main())
