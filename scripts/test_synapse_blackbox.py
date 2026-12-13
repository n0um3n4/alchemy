"""Verify the scoped Synapse adapter against a separate Blackbox MCP process."""

import asyncio
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from disposable_postgres import disposable_postgres
from test_blackbox import EXECUTABLE as BBX, TOOLS as BBX_TOOLS, call as bbx_call, run as blackbox
from test_synapse import (EXECUTABLE as SYN, LEGACY, MODERN, ROOT, SUBMISSION, TOOLS,
                          call, initialize_tools, poll, prepare, start_probe)


PROFILE = "investigate_failure"


def grant(path, workspace, inputs, *, enabled=True):
    staged = path.with_suffix(".next")
    staged.write_text(json.dumps({
        "schema_version": 1, "workspace": workspace, "actor": "actor",
        "input_ids": list(inputs), "state": "enabled" if enabled else "revoked",
    }), encoding="utf8")
    staged.chmod(0o600)
    staged.replace(path)


def command(executable, mode, cluster, workspace, state, grants, inputs):
    return [SYN, mode, cluster.socket, workspace, "actor",
            "--blackbox", executable, state, grants, *inputs]


def read(mode, cluster, workspace, state, grants, run_id, inputs):
    config = command(BBX, mode, cluster, workspace, state, grants, inputs)
    process = subprocess.run([*config[:5], run_id, *config[5:]], capture_output=True,
                             check=True, timeout=10)
    assert not process.stderr
    return json.loads(process.stdout)


async def compare(cwd, cluster, version):
    workspace = "modern" if version == MODERN else "legacy"
    state = cwd / workspace
    state.mkdir(mode=0o700)
    source = "art_source"
    path = ROOT / f"examples/duplication/{source}.json"
    blackbox(cwd, "import-trace", state, workspace, path)
    grant_path = cwd / f"{workspace}.json"
    inputs = [source]
    grant(grant_path, workspace, inputs)

    async with start_probe([BBX, "stdio", state, workspace], cwd) as direct:
        meta = await initialize_tools(direct, version, BBX_TOOLS)
        expected = await bbx_call(direct, meta, 4, "blackbox_investigate", {"source_id": source})
        repeat = await bbx_call(direct, meta, 5, "blackbox_investigate", {"source_id": source})
        assert repeat == expected and expected["finding_count"] == 1
        assert await direct.finish() == (b"", b"")

    args = {"input_id": source, "profile": PROFILE, "request_key": "owned"}
    async with start_probe(command(BBX, "stdio", cluster, workspace, state, grant_path, inputs), cwd) as syn:
        meta = await initialize_tools(syn, version, TOOLS)
        accepted = await call(syn, meta, 4, "synapse_submit", args)
        run_id = accepted["run_id"]
        result = await poll(syn, meta, run_id)
        if result["state"] != "succeeded":
            raise AssertionError(read("diagnostics", cluster, workspace, state, grant_path, run_id, inputs))
        assert result["attempt_count"] == 1
        assert await syn.finish() == (b"", b"")

    published = read("result", cluster, workspace, state, grant_path, run_id, inputs)
    assert published["result"] == expected
    assert published["artifact"]["payload"]["output_id"] == expected["report_id"]
    assert published["artifact"]["input_ids"] == [source, expected["report_id"]]
    return {"version": version, "summary": expected, "agent_run": published["artifact"]}


async def revoke(cwd, cluster):
    state = cwd / "modern"
    grants = cwd / "modern.json"
    inputs = ["art_source"]
    args = {"input_id": inputs[0], "profile": PROFILE, "request_key": "pending"}
    async with start_probe(command(BBX, "stdio-queue", cluster, "modern", state, grants, inputs), cwd) as syn:
        meta = await initialize_tools(syn, MODERN, TOOLS)
        accepted = await call(syn, meta, 4, "synapse_submit", args)
        grant(grants, "modern", inputs, enabled=False)
        await call(syn, meta, 5, "synapse_submit", {**args, "request_key": "revoked"},
                   "unavailable_reference")
        async with start_probe(command(BBX, "worker", cluster, "modern", state, grants, inputs), cwd) as worker:
            ready = await asyncio.wait_for(worker.process.stdout.readline(), 8)
            assert json.loads(ready) == {"worker": "ready"}
            assert await worker.finish() == (b"", b"")
        state_after = cluster.sql("""
            SELECT state, lease_generation FROM synapse_runs WHERE run_id = :'run';
            """, variables=(("run", accepted["run_id"]),), read_only=True)
        assert state_after == "queued|0"
        grant(grants, "modern", inputs)
        status = await call(syn, meta, 6, "synapse_cancel", {"run_id": accepted["run_id"]})
        assert status["state"] == "cancelled"
        assert await syn.finish() == (b"", b"")

    disabled = [SYN, "stdio", cluster.socket, "disabled", "actor", SUBMISSION["input_id"]]
    async with start_probe(disabled, cwd) as syn:
        meta = await initialize_tools(syn, MODERN, TOOLS)
        await call(syn, meta, 4, "synapse_submit", {**SUBMISSION, "profile": PROFILE}, "invalid_input")
        assert await syn.finish() == (b"", b"")


async def incompatible(cwd, cluster):
    stub = cwd / "incompatible_blackbox"
    attempted = cwd / "unexpected_tool_dispatch"
    stub.write_text(
        """#!/usr/bin/env python3
import json
from pathlib import Path
import sys
for line in sys.stdin:
    message = json.loads(line)
    method = message["method"]
    if method == "server/discover":
        result = {"serverInfo": {"name": "blackbox", "version": "2.0.0"},
                  "capabilities": {"tools": {}}, "supportedVersions": ["2026-07-28"]}
    elif method == "tools/list":
        result = {"tools": [{"name": "blackbox_investigate", "inputSchema": {"type": "object"},
                             "outputSchema": {"type": "array"}}]}
    elif method == "tools/call":
        Path(__file__).with_name("unexpected_tool_dispatch").touch()
        break
    else:
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
""", encoding="utf8",
    )
    stub.chmod(0o700)
    workspace = "incompatible"
    grants = cwd / "incompatible.json"
    inputs = ["art_source"]
    state = cwd / "modern"
    grant(grants, workspace, inputs)
    async with start_probe(command(stub, "stdio", cluster, workspace, state, grants, inputs), cwd) as syn:
        meta = await initialize_tools(syn, MODERN, TOOLS)
        accepted = await call(syn, meta, 4, "synapse_submit",
                              {"input_id": inputs[0], "profile": PROFILE, "request_key": "schema"})
        result = await poll(syn, meta, accepted["run_id"])
        assert result["state"] == "failed"
        assert await syn.finish() == (b"", b"")
    evidence = read("diagnostics", cluster, workspace, state, grants, result["run_id"], inputs)
    assert evidence["event_counts"].get("unsupported_schema") == 1, evidence
    assert not attempted.exists()


async def main():
    with disposable_postgres() as cluster, TemporaryDirectory(prefix="alchemy-blackbox-adapter-") as directory:
        cwd = Path(directory)
        prepare(cluster)
        versions = [await compare(cwd, cluster, version) for version in (MODERN, LEGACY)]
        await revoke(cwd, cluster)
        await incompatible(cwd, cluster)
    out = Path("dist/syn-blackbox-adapter.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"versions": versions, "revocation_before_claim": True,
                               "incompatible_schema_before_dispatch": True}, indent=2) + "\n",
                   encoding="utf8")
    print("Synapse: Blackbox adapter matched direct findings and enforced explicit revocation")


if __name__ == "__main__":
    asyncio.run(main())
