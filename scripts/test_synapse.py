"""Verify the supervised Synapse prototype against disposable PostgreSQL."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from jsonschema import Draft202012Validator

from disposable_postgres import ADMIN, SERVER_ENV, disposable_postgres

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "probes"))
from check_stdio import (LEGACY, MODERN, PRODUCT_TOOLS, check_tool_failure,
                         initialize_tools, start_probe)


PROJECT = ROOT / "elixir/synapse"
EXECUTABLE = PROJECT / "synapse"
TOOLS = {name: contract for name, contract in PRODUCT_TOOLS.items() if name.startswith("synapse_")}
INPUTS = ("inventory_baseline", "inventory_corrected")
SUBMISSION = {"input_id": INPUTS[0], "profile": "inventory_summary", "request_key": "one_run"}
RETRY = {"invalid_input": "correct_request", "conflict": "reconcile",
         "unavailable_reference": "resolve_reference"}


def prepare(lab):
    assert lab.sql("SHOW listen_addresses;", read_only=True) == ""
    lab.sql((PROJECT / "priv/submissions.sql").read_text(encoding="utf8"))


def setup_command(executable, lab, workspace, actor="actor"):
    return [executable, "stdio", lab.socket, workspace, actor, *INPUTS]


async def call(wire, meta, number, name, args, error=None):
    response = await wire.request(number, "tools/call", {**meta, "name": name, "arguments": args})
    if error:
        await check_tool_failure(wire, response, error, RETRY[error])
        return None
    result = response["result"]
    assert result["isError"] is False, result
    value = result["structuredContent"]
    Draft202012Validator(TOOLS[name]["outputSchema"]).validate(value)
    return value


async def poll(wire, meta, run_id):
    deadline = monotonic() + 10
    number = 20
    while monotonic() < deadline:
        status = await call(wire, meta, number, "synapse_status", {"run_id": run_id})
        if status["state"] not in {"queued", "running"}:
            return status
        number += 1
        await asyncio.sleep(0.025)
    raise AssertionError("Synapse worker did not reach a terminal state")


def read_result(executable, lab, cwd, workspace, run_id):
    response = subprocess.run(
        [executable, "result", lab.socket, workspace, "actor", run_id, *INPUTS],
        cwd=cwd, capture_output=True, timeout=10, check=True,
    )
    assert not response.stderr, response.stderr
    return json.loads(response.stdout)


def read_diagnostics(executable, lab, cwd, workspace, run_id):
    command = [executable, "diagnostics", lab.socket, workspace]
    result = subprocess.run(
        [*command, "actor", run_id, *INPUTS], cwd=cwd, capture_output=True, timeout=10, check=True,
    )
    assert result.stderr == b""
    events = json.loads(result.stdout)
    assert events["state"] == "succeeded" and events["event_counts"]["dispatched"] == 4
    denied = subprocess.run(
        [*command, "other", run_id, *INPUTS], cwd=cwd, capture_output=True, timeout=10,
    )
    assert denied.returncode == 1 and denied.stdout == b""
    assert json.loads(denied.stderr) == {"code": "unavailable_reference"}
    return events


async def exercise(executable, cwd, lab, version):
    workspace = "modern" if version == MODERN else "legacy"
    command = setup_command(executable, lab, workspace)
    async with start_probe(command, cwd) as wire:
        meta = await initialize_tools(wire, version, TOOLS)
        accepted = await call(wire, meta, 4, "synapse_submit", SUBMISSION)
        run_id = accepted["run_id"]
        assert accepted["state"] == "queued"
        await call(wire, meta, 5, "synapse_submit",
                   {**SUBMISSION, "profile": "unknown", "request_key": "unknown"}, "invalid_input")
        replay = await call(wire, meta, 6, "synapse_submit", SUBMISSION)
        assert replay["run_id"] == run_id
        await call(wire, meta, 7, "synapse_submit", {**SUBMISSION, "input_id": INPUTS[1]}, "conflict")
        await call(wire, meta, 8, "synapse_submit",
                   {**SUBMISSION, "input_id": "unknown"}, "unavailable_reference")
        status = await poll(wire, meta, run_id)
        assert status["state"] == "succeeded" and status["attempt_count"] == 4, status
        assert status["steps"] == [{"step_id": f"step_{i}", "state": "succeeded", "attempt_count": 1}
                                   for i in range(4)]
        cancel = await call(wire, meta, 9, "synapse_cancel", {"run_id": run_id})
        assert cancel == {"run_id": run_id, "state": "succeeded", "accepted": False}
        assert await wire.finish() == (b"", b"") and wire.process.returncode == 0

    approved = read_result(executable, lab, cwd, workspace, run_id)
    schema = json.loads((ROOT / "contracts/v1/duplication.schema.json").read_text())
    Draft202012Validator(schema).validate(approved["artifact"])
    assert approved["artifact"]["artifact_id"] == status["artifact_id"]
    assert approved["result"] == [{"role": "count", "value": 2}, {"role": "discrepancy", "value": 1}]

    async with start_probe(command, cwd) as replay_wire:
        meta = await initialize_tools(replay_wire, version, TOOLS)
        assert await call(replay_wire, meta, 4, "synapse_submit", SUBMISSION) == {
            "run_id": run_id, "state": "succeeded",
        }
        assert await replay_wire.finish() == (b"", b"") and replay_wire.process.returncode == 0

    async with start_probe(setup_command(executable, lab, workspace, "other"), cwd) as other:
        meta = await initialize_tools(other, version, TOOLS)
        await call(other, meta, 4, "synapse_status", {"run_id": run_id}, "unavailable_reference")
        await call(other, meta, 5, "synapse_cancel", {"run_id": run_id}, "unavailable_reference")
        assert await other.finish() == (b"", b"") and other.process.returncode == 0

    counts = lab.sql("""
        SELECT (SELECT count(*) FROM synapse_runs WHERE workspace_id = :'workspace'),
               (SELECT count(*) FROM synapse_events WHERE run_id = :'run' AND kind = 'admitted'),
               (SELECT count(*) FROM synapse_events WHERE run_id = :'run' AND kind = 'succeeded');
        """, variables=(("workspace", workspace), ("run", run_id)), read_only=True)
    assert counts == "1|1|1", counts
    return {"protocol_version": version, "accepted": accepted, "status": status,
            "typed_result": approved, "durable_runs": 1, "admissions": 1, "terminal_events": 1,
            "diagnostics": read_diagnostics(executable, lab, cwd, workspace, run_id),
            "wire": wire.events, "reconnect": replay_wire.events, "other_actor": other.events}


async def exercise_backpressure(cwd, lab, version):
    workspace = "modern_busy" if version == MODERN else "legacy_busy"
    command = [EXECUTABLE, "stdio-queue", lab.socket, workspace, "actor", *INPUTS]
    refused = {**SUBMISSION, "request_key": "would_overflow"}
    async with start_probe(command, cwd) as wire:
        meta = await initialize_tools(wire, version, TOOLS)
        lock = await asyncio.create_subprocess_exec(
            lab.binaries / "psql", "-XAtwq", "-U", ADMIN, "-h", lab.socket, "-d", "postgres",
            "-v", "ON_ERROR_STOP=1", env=SERVER_ENV, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            lock.stdin.write(b"BEGIN; LOCK TABLE synapse_runs; SELECT 'held';\n")
            await lock.stdin.drain()
            assert await asyncio.wait_for(lock.stdout.readline(), 5) == b"held\n"
            for number in range(4, 21):
                await wire.send({"id": number, "method": "tools/call", "params": {
                    **meta, "name": "synapse_submit", "arguments": refused if number == 20 else SUBMISSION,
                }})
            overflow = await wire.receive()
            assert overflow["id"] == 20, overflow
            correlation = await check_tool_failure(wire, overflow, "busy", "backoff")
        finally:
            _, errors = await asyncio.wait_for(lock.communicate(b"ROLLBACK;\n"), 5)
            assert not errors and lock.returncode == 0, errors

        replies = [await wire.receive() for _ in range(16)]
        assert {reply["id"] for reply in replies} == set(range(4, 20))
        original = {reply["result"]["structuredContent"]["run_id"] for reply in replies}
        assert len(original) == 1 and all(not reply["result"]["isError"] for reply in replies)
        keys = lab.sql("SELECT request_key FROM synapse_runs WHERE workspace_id = :'workspace';",
                       variables=(("workspace", workspace),), read_only=True)
        assert keys == SUBMISSION["request_key"], keys
        retried = await call(wire, meta, 21, "synapse_submit", refused)
        assert retried["state"] == "queued" and retried["run_id"] not in original
        assert await wire.finish() == (b"", b"")
    return {"protocol_version": version, "capacity": 16, "correlation_id": correlation,
            "refused_request_retried": retried, "wire": wire.events}


def exunit(lab):
    process = subprocess.run(
        ["mix", "test", "--warnings-as-errors"], cwd=PROJECT, text=True, capture_output=True,
        env={**os.environ, "MIX_ENV": "test", "ALCHEMY_SYN_TEST_SOCKET": str(lab.socket)}, timeout=150,
    )
    print(process.stdout, end="")
    if process.stderr:
        print(process.stderr, end="", file=sys.stderr)
    process.check_returncode()
    reports = re.findall(r"SYN-1\.4 (\{[^\n]+\})", process.stdout)
    assert len(reports) == 1, reports
    diagnostics = re.findall(r"SYN-2\.3 (\{[^\n]+\})", process.stdout)
    assert len(diagnostics) == 1, diagnostics
    assert "ALCHEMY_SYN_DIAGNOSTIC_DUMMY_203" not in process.stdout + process.stderr
    path = Path("dist/syn-2-diagnostics.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(json.loads(diagnostics[0]), indent=2) + "\n", encoding="utf8")
    return json.loads(reports[0])


async def main(output):
    with disposable_postgres() as db:
        prepare(db)
        race = exunit(db)
    with disposable_postgres() as db, TemporaryDirectory(prefix="alchemy-synapse-") as directory:
        prepare(db)
        version = db.sql("SHOW server_version;", read_only=True)
        cases = [await exercise(EXECUTABLE, Path(directory), db, protocol) for protocol in (MODERN, LEGACY)]
        backpressure = [await exercise_backpressure(Path(directory), db, protocol) for protocol in (MODERN, LEGACY)]
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({"postgresql": version, "cancellation": race, "cases": cases,
                                      "transport_backpressure": backpressure},
                                     indent=2) + "\n", encoding="utf8")
    print("Synapse: durable replay, scoped status and ordered results passed on both MCP revisions")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    asyncio.run(main(parser.parse_args().output))
