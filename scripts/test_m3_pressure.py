"""Exercise beta time limits and recover owned state on disposable Linux processes."""

import argparse
import asyncio
from contextlib import closing, contextmanager, nullcontext
import json
import os
from pathlib import Path
import select
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic

from disposable_postgres import disposable_postgres
from test_ack_limits import resident_peak
from test_blackbox import EXECUTABLE as BBX, TOOLS as BBX_TOOLS, run as blackbox
from test_entropy import TOOLS as ENT_TOOLS, cli as entropy
from test_paradox import TOOLS as PAR_TOOLS, cli as paradox, records
from test_synapse import (EXECUTABLE as SYN, INPUTS, MODERN, SUBMISSION, TOOLS as SYN_TOOLS,
                          call, initialize_tools, poll, prepare, start_probe)

from test_m3_upgrade import ENTROPY, EXAMPLE, PAR, SCOPE, private


QUOTA = ["prlimit", "--nofile=256:256", "--cpu=30:30"]
RUST_QUOTA = [*QUOTA, "--as=268435456:268435456", "--"]


def child_pids(parent):
    children = set()
    for task in Path(f"/proc/{parent}/task").glob("*/children"):
        try:
            children.update(map(int, task.read_text(encoding="ascii").split()))
        except FileNotFoundError:
            continue
    for child in list(children):
        children.update(child_pids(child))
    return children


async def until(check):
    start = monotonic()
    while monotonic() - start < 5:
        if result := check():
            return result
        await asyncio.sleep(0.01)
    raise AssertionError("expected process boundary was not observed")


@contextmanager
def locked(database):
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        try:
            yield
        finally:
            writer.rollback()


def code(frame):
    if "error" in frame:
        return frame["error"]["code"]
    result = frame["result"]
    return result["structuredContent"]["code"] if result["isError"] else None


def frame(meta, request_id, tool, arguments):
    return {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {**meta, "name": tool, "arguments": arguments}}


async def burst(wire, meta, size, tool, arguments):
    ids = set(range(20, 20 + size))
    await wire.write(b"".join(json.dumps(frame(meta, n, tool, arguments)).encode() + b"\n"
                              for n in sorted(ids)))
    return ids


async def cancel(wire, meta, request_id):
    await wire.send({"method": "notifications/cancelled", "params": {**meta, "requestId": request_id}})


async def rust_pressure(cwd, command, tools, tool, arguments, rows, *, limit=1, database=None, trace=None):
    modes = {}
    for mode in ("deadline", "cancel", "disconnect"):
        count = rows()
        async with start_probe(command, cwd) as wire:
            meta = await initialize_tools(wire, MODERN, tools)
            pid = await until(lambda: min(child_pids(wire.process.pid), default=0)) if trace else wire.process.pid
            with (locked(database) if database else nullcontext()):
                started = monotonic()
                outstanding = await burst(wire, meta, 24, tool, arguments)
                rejected = 24 - limit
                for _ in range(rejected):
                    refused = await wire.receive()
                    assert code(refused) == "busy", refused
                    outstanding.remove(refused["id"])
                assert {(await wire.diagnostic())["code"] for _ in range(rejected)} == {"busy"}
                assert len(outstanding) == limit
                peak = resident_peak(pid)
                if mode == "deadline":
                    failures = [await wire.receive() for _ in outstanding]
                    assert {result["id"] for result in failures} == outstanding, failures
                    assert {code(result) for result in failures} == {"deadline"}, failures
                    assert {(await wire.diagnostic())["code"] for _ in outstanding} == {"deadline"}
                elif mode == "cancel":
                    for active in sorted(outstanding):
                        await cancel(wire, meta, active)
                    assert (await wire.request(100, "tools/list", meta))["result"]["tools"]
                stdout, stderr = await wire.finish()
                assert wire.process.returncode == 0
                if mode == "disconnect" and stdout:
                    drained = [json.loads(line) for line in stdout.splitlines()]
                    assert {item["id"] for item in drained} <= outstanding
                    assert all(code(item) == "deadline" for item in drained)
                    diagnostics = [json.loads(line) for line in stderr.splitlines()]
                    assert diagnostics == [item["result"]["structuredContent"] for item in drained]
                else:
                    assert not stdout and not stderr, (mode, stdout, stderr)
        assert rows() == count
        modes[mode] = {"admitted": limit, "busy": rejected, "unowned_after_stop": 0,
                       "failure_code": "deadline" if mode == "deadline" else None,
                       "peak_rss_kib": peak, "elapsed_ms": round((monotonic() - started) * 1000)}
    async with start_probe(command[trace:] if trace else command, cwd) as recovered:
        meta = await initialize_tools(recovered, MODERN, tools)
        result = await recovered.request(4, "tools/call", frame(meta, 4, tool, arguments)["params"])
        assert result["result"]["isError"] is False
        assert await recovered.finish() == (b"", b"")
    assert rows() == count + 1
    return {"cases": modes, "successful_retry": True}


async def check_rust(cwd, tracer):
    state = private(cwd, "par_pressure")
    database = state / "artifacts.sqlite"
    paradox(PAR, cwd, "import", state, SCOPE, EXAMPLE / "art_history.json")
    paradox(PAR, cwd, "grant", state, SCOPE, "art_history")
    par = await rust_pressure(cwd, [*RUST_QUOTA, PAR, "stdio", state, SCOPE], PAR_TOOLS,
                              "paradox_check", {"history_id": "art_history"},
                              lambda: records(database, "verdicts"), limit=4, database=database)

    state = private(cwd, "ent_pressure")
    for variant, value in (("base", 1), ("head", 2)):
        tree = private(cwd, variant)
        (tree / "store.ex").write_text(f"defmodule Inventory.Store do\n  def read, do: {value}\nend\n",
                                     encoding="utf8")
        entropy(ENTROPY, cwd, "snapshot", state, SCOPE, variant, tree)
    entropy(ENTROPY, cwd, "diff", state, SCOPE, "change", "base", "head")
    target = state / SCOPE / "diff_change.data"
    prefix = [tracer, "-f", "-qq", "--kill-on-exit", "-o", cwd / "trace.log", "-P", target,
              "-e", "trace=open,openat,openat2", "-e", "inject=open,openat,openat2:delay_enter=5500ms"]
    ent = await rust_pressure(cwd, [*prefix, *RUST_QUOTA, ENTROPY, "stdio", state, SCOPE], ENT_TOOLS,
                              "entropy_impact", {"diff_id": "change"},
                              lambda: len(list((state / SCOPE).glob("report_*.data"))), limit=4, trace=len(prefix))
    assert "(DELAYED)" in (cwd / "trace.log").read_text(encoding="utf8")
    return {"paradox": par, "entropy": ent}


async def check_blackbox(cwd):
    state = private(cwd, "bbx_pressure")
    database = state / "blackbox.sqlite"
    blackbox(cwd, "import-trace", state, SCOPE, EXAMPLE / "art_source.json")
    command = [*QUOTA, "--", BBX, "stdio", state, SCOPE]
    tool, arguments = "blackbox_investigate", {"source_id": "art_source"}
    report = {}
    async with start_probe(command, cwd) as wire:
        meta = await initialize_tools(wire, MODERN, BBX_TOOLS)
        with locked(database):
            ids = await burst(wire, meta, 48, tool, arguments)
            responses = [await wire.receive() for _ in ids]
            assert {response["id"] for response in responses} == ids
            outcomes = [code(response) for response in responses]
            assert set(outcomes) == {"deadline", "busy"}, outcomes
            admitted = outcomes.count("deadline")
            assert 1 <= admitted <= 16
            failures = [response["result"]["structuredContent"] for response in responses]
            retry = {"deadline": "reconcile", "busy": "backoff"}
            assert all(failure["retry"] == retry[failure["code"]] for failure in failures)
            by_correlation = {failure["correlation_id"]: failure for failure in failures}
            diagnostics = [await wire.diagnostic() for _ in ids]
            assert len(by_correlation) == len(ids)
            assert {entry["correlation_id"]: entry for entry in diagnostics} == by_correlation
            report.update(queued=admitted, rejected=48 - admitted, overload_code="busy",
                          failure_code="deadline", peak_rss_kib=resident_peak(wire.process.pid))
        assert await wire.finish() == (b"", b"")
    assert records(database, "records") == 1

    for mode in ("cancel", "disconnect"):
        async with start_probe(command, cwd) as wire:
            meta = await initialize_tools(wire, MODERN, BBX_TOOLS)
            before = child_pids(wire.process.pid)
            with locked(database):
                await burst(wire, meta, 1, tool, arguments)
                child = await until(lambda: min(child_pids(wire.process.pid) - before, default=0))
                descriptor = os.pidfd_open(child)
                try:
                    if mode == "cancel":
                        await cancel(wire, meta, 20)
                        assert (await wire.request(100, "tools/list", meta))["result"]["tools"]
                    stdout, diagnostics = await wire.finish()
                    assert not stdout and (not diagnostics or json.loads(diagnostics)["code"] == "deadline")
                    ready, _, _ = await asyncio.to_thread(select.select, [descriptor], [], [], 2)
                    assert ready
                finally:
                    os.close(descriptor)
        assert records(database, "records") == 1

    async with start_probe(command, cwd) as healthy:
        meta = await initialize_tools(healthy, MODERN, BBX_TOOLS)
        result = await healthy.request(4, "tools/call", frame(meta, 4, tool, arguments)["params"])
        assert result["result"]["structuredContent"]["finding_count"] == 1
        assert await healthy.finish() == (b"", b"")
    return {**report, "unowned_after_stop": 0, "successful_retry": True}


async def check_synapse(cwd):
    with disposable_postgres() as cluster:
        prepare(cluster)
        command = [*QUOTA, "--", SYN, "stdio-queue", cluster.socket, SCOPE, "actor", *INPUTS]
        queued = []
        async with start_probe(command, cwd) as frontend:
            meta = await initialize_tools(frontend, MODERN, SYN_TOOLS)
            for n in range(16):
                run = await call(frontend, meta, 10 + n, "synapse_submit",
                                 {**SUBMISSION, "request_key": f"pressure_{n}"})
                assert run["state"] == "queued"
                queued.append(run["run_id"])
            rejected = await frontend.request(100, "tools/call", frame(meta, 100, "synapse_submit",
                                               {**SUBMISSION, "request_key": "overflow"})["params"])
            assert code(rejected) == "busy" and (await frontend.diagnostic())["code"] == "busy"
            peak = resident_peak(frontend.process.pid)
            assert await frontend.finish() == (b"", b"")
        assert cluster.sql("SELECT count(*) FROM synapse_runs WHERE state = 'queued';", read_only=True) == "16"

        cluster.sql("UPDATE synapse_runs SET deadline_at = statement_timestamp() WHERE run_id = :'expired';",
                    variables=(("expired", queued[0]),))
        async with start_probe(command, cwd) as reconnect:
            meta = await initialize_tools(reconnect, MODERN, SYN_TOOLS)
            for n, run_id in enumerate(queued[1:]):
                cancelled = await call(reconnect, meta, 10 + n, "synapse_cancel", {"run_id": run_id})
                assert cancelled["accepted"] and cancelled["state"] == "cancelled"
            worker = [*QUOTA, "--", SYN, "worker", cluster.socket, SCOPE, "actor", *INPUTS]
            async with start_probe(worker, cwd) as replacement:
                ready = await asyncio.wait_for(replacement.process.stdout.readline(), 5)
                assert json.loads(ready) == {"worker": "ready"}
                expired = await poll(reconnect, meta, queued[0])
                assert expired["state"] == "failed" and expired["attempt_count"] == 0
                fresh = await call(reconnect, meta, 90, "synapse_submit",
                                   {**SUBMISSION, "request_key": "restored"})
                assert (await poll(reconnect, meta, fresh["run_id"]))["state"] == "succeeded"
                peak = max(peak, resident_peak(replacement.process.pid))
                assert await replacement.finish() == (b"", b"")
            assert await reconnect.finish() == (b"", b"")
        assert cluster.sql("SELECT count(*) FROM synapse_events WHERE kind='deadline';", read_only=True) == "1"
        assert cluster.sql("SELECT count(*) FROM synapse_runs WHERE state IN ('queued','running') OR lease_owner IS NOT NULL;",
                           read_only=True) == "0"
    return {"queued": 16, "busy": 1, "cancelled": 15, "failure_code": "deadline",
            "unowned_after_stop": 0, "peak_rss_kib": peak, "successful_retry": True}


async def main(tracer):
    ack = json.loads(Path("dist/ack-2-limits.json").read_bytes())
    assert ack["burst"]["active_after_disconnection"] == ack["deadline"]["active_after_failure"] == 0
    with TemporaryDirectory(prefix="alchemy-m3-pressure-") as temporary:
        cwd = Path(temporary)
        report = {
            "ackcident": ack,
            **await check_rust(cwd, tracer),
            "blackbox": await check_blackbox(cwd),
            "synapse": await check_synapse(cwd),
        }
    Path("dist/m3-pressure.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print("M3: bounded admission, cancellation, timeout and recovery passed on all five betas")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strace", default="strace")
    asyncio.run(main(parser.parse_args().strace))
