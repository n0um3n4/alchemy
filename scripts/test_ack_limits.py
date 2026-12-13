"""Exercise ACKcident's admission, worker deadline, and recorder limits."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic

from disposable_postgres import disposable_postgres
from test_ack_control import ARGS, decision, until
from test_ackcident import TOOLS, binary, denied, finished, initialize_tools, records, start_probe, success
from check_stdio import MODERN


def worker(work, flood=False):
    filename = work / ("flood_worker" if flood else "holding_worker")
    filename.write_text(f"""#!/usr/bin/env python3
import os
from pathlib import Path
import sys

assert sys.argv[1] == '--lease-stdin' and os.read(0, 1) == b'\\x01'
Path(__file__).with_name('worker_' + sys.argv[3]).write_text(str(os.getpid()))
if {flood!r}:
    while True:
        os.write(1, b'x' * 4096)
else:
    os.read(0, 1)
""", encoding="utf8")
    filename.chmod(0o700)
    return filename


def command(executable, state, worker_path, socket):
    return [executable, "stdio", state, "lab", "--lab", worker_path, socket]


def alive(work, run_id):
    marker = work / f"worker_{run_id}"
    if not marker.is_file() or not (pid := marker.read_text(encoding="utf8")):
        return False
    return Path(f"/proc/{int(pid)}").exists()


def active(state):
    journal = state / "runs.sqlite"
    with closing(sqlite3.connect(f"{journal.as_uri()}?mode=ro", uri=True)) as connection:
        return connection.execute("SELECT COUNT(*) FROM runs WHERE ended_at IS NULL").fetchone()[0]


def resident_peak(pid):
    for line in Path(f"/proc/{pid}/status").read_text(encoding="utf8").splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    raise AssertionError(("missing RSS high-water mark", pid))


async def check_burst(executable, work, socket):
    state = work / "burst"
    jobs = 100
    async with start_probe(command(executable, state, worker(work), socket), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        frames = b"".join(
            json.dumps({"jsonrpc": "2.0", "id": index, "method": "tools/call", "params": {
                **meta, "name": "ackcident_run", "arguments": {**ARGS, "request_key": f"burst_{index}"},
            }}).encode() + b"\n" for index in range(10, 10 + jobs)
        )

        started = monotonic()
        await wire.write(frames)
        responses = [await wire.receive() for _ in range(jobs)]
        elapsed = monotonic() - started
        assert elapsed < 5, elapsed
        assert {response["id"] for response in responses} == set(range(10, 10 + jobs)), responses
        admitted = {}
        rejected = []
        for response in responses:
            result = response["result"]
            body = result["structuredContent"]
            if result["isError"]:
                assert (body["code"], body["retry"]) == ("busy", "backoff"), response
                rejected.append(body)
            else:
                assert body["state"] == "admitted", response
                admitted[response["id"]] = body["run_id"]
        assert 1 <= len(admitted) == len(set(admitted.values())) <= 4, admitted
        initial_admissions = len(admitted)
        events = [await wire.diagnostic() for _ in rejected]
        assert sorted(rejected, key=lambda event: event["correlation_id"]) == sorted(
            events, key=lambda event: event["correlation_id"],
        )
        first_request, first_run = next(iter(admitted.items()))
        next_request = 200
        while len(admitted) < 4:
            added = await success(wire, meta, next_request, "ackcident_run", {
                **ARGS, "request_key": f"fill_{next_request}",
            })
            admitted[next_request] = added["run_id"]
            next_request += 1
        await until(lambda: all(alive(work, run_id) for run_id in admitted.values()))
        await denied(wire, meta, next_request, {**ARGS, "request_key": "full_journal"}, "busy", "backoff")
        next_request += 1
        replay = await success(wire, meta, next_request, "ackcident_run", {
            **ARGS, "request_key": f"burst_{first_request}",
        })
        assert replay["run_id"] == first_run
        journal = state / "runs.sqlite"
        assert records(journal, "runs") == records(journal, "run_recipes") == active(state) == 4
        peak = resident_peak(wire.process.pid)

        for run_id in admitted.values():
            next_request += 1
            await success(wire, meta, next_request, "ackcident_cancel", {"run_id": run_id})
            last_request, status = await asyncio.wait_for(finished(wire, meta, next_request, run_id), 5)
            assert status["state"] == "cancelled" and not alive(work, run_id)
            next_request = last_request
        assert active(state) == 0
        fresh = await success(wire, meta, next_request + 1, "ackcident_run", {**ARGS, "request_key": "after_drain"})
        assert fresh["state"] == "admitted"
        assert await wire.finish() == (b"", b"")
    assert decision(state, fresh["run_id"])[0] == "cancelled"
    return {"requested": jobs, "burst_admitted": initial_admissions, "maximum_active": len(admitted), "busy": len(rejected),
            "elapsed_ms": round(elapsed * 1000), "duplicate_reused_lease": True, "peak_rss_kib": peak,
            "active_after_disconnection": active(state)}


async def check_termination(executable, work, socket, *, flood):
    state = work / ("oversized" if flood else "deadline")
    async with start_probe(command(executable, state, worker(work, flood), socket), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        started = monotonic()
        run = await success(wire, meta, 4, "ackcident_run", {**ARGS, "request_key": "interrupt"})
        _, status = await asyncio.wait_for(finished(wire, meta, 4, run["run_id"]), 5 if flood else 35)
        elapsed = monotonic() - started
        assert status == {"run_id": run["run_id"], "state": "failed", "attempt_count": 0}, status
        assert (work / f"worker_{run['run_id']}").is_file()
        assert not alive(work, run["run_id"]) and active(state) == 0
        assert decision(state, run["run_id"])[2] == ("needs_review" if flood else "deadline")
        if not flood:
            assert 29 <= elapsed < 35, elapsed
        assert await wire.finish() == (b"", b"")
    return {"elapsed_ms": round(elapsed * 1000), "failure_code": decision(state, run["run_id"])[2],
            "active_after_failure": active(state)}


async def check_storage(executable, work, socket):
    state = work / "retained"
    async with start_probe(command(executable, state, worker(work), socket), work) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        journal = state / "runs.sqlite"
        with closing(sqlite3.connect(journal)) as connection, connection:
            connection.executemany("""
                INSERT INTO runs (workspace, run_id, request_key, fingerprint, state, ended_at)
                VALUES ('lab', ?, ?, zeroblob(32), 'completed', 1)
            """, ((f"run_{index}", f"key_{index}") for index in range(1024)))
        await denied(wire, meta, 4, {**ARGS, "request_key": "at_capacity"}, "busy", "backoff")
        assert records(journal, "runs") == 1024 and active(state) == records(journal, "run_recipes") == 0
        assert await wire.finish() == (b"", b"")

    oversized = work / "oversized_worker"
    with oversized.open("wb") as image:
        image.truncate(32 * 1024 * 1024 + 1)
    oversized.chmod(0o700)
    state = work / "rejected_image"
    async with start_probe(command(executable, state, oversized, socket), work) as wire:
        out, err = await wire.finish()
        assert wire.process.returncode == 1 and not out
        assert json.loads(err)["code"] == "unavailable_reference"
        assert not state.exists()

    return {"retained_run_cap": 1024, "oversized_worker_rejected": True}


async def main():
    with disposable_postgres() as cluster, TemporaryDirectory(prefix="alchemy-ack-limits-") as name:
        executable, work = binary(), Path(name)
        report = {"burst": await check_burst(executable, work, cluster.socket)}
        report["storage"] = await check_storage(executable, work, cluster.socket)
        flood, deadline = await asyncio.gather(*(
            check_termination(executable, work, cluster.socket, flood=flood) for flood in (True, False)
        ))
        report.update(oversized_recording=flood, deadline=deadline)
    destination = Path("dist/ack-2-limits.json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(f"ACKcident: {report['burst']['burst_admitted']} of 100 starts admitted, four-slot limit verified, "
          "workers reaped on overflow, deadline and EOF")


if __name__ == "__main__":
    asyncio.run(main())
