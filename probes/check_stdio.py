"""Exercise the test-only servers through stdio JSON-RPC."""

import asyncio
import json
from pathlib import Path

from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]
PROBE_TOOL = json.loads((ROOT / "contracts/v1/probe-tool.json").read_text(encoding="utf8"))
MODERN = "2026-07-28"
LEGACY = "2025-11-25"
PROTOCOL = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
TIMEOUT = 10
MAX_FRAME = 1024 * 1024


async def send(process, frame, split=False):
    encoded = json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n"
    if split:
        process.stdin.write(encoded[:5])
        await asyncio.wait_for(process.stdin.drain(), TIMEOUT)
        encoded = encoded[5:]
    process.stdin.write(encoded)
    await asyncio.wait_for(process.stdin.drain(), TIMEOUT)


async def receive(process):
    line = await asyncio.wait_for(process.stdout.readline(), TIMEOUT)
    assert line, "EOF while waiting for a probe response"
    response = json.loads(line)
    assert response["jsonrpc"] == "2.0", response
    assert ("result" in response) != ("error" in response), response
    return response


async def request(process, request_id, method, params, *, split=False):
    await send(process, {"id": request_id, "method": method, "params": params}, split)
    response = await receive(process)
    assert response["id"] == request_id, response
    return response


async def exercise_deadline(process, slow):
    response = await request(process, 7, "tools/call", slow)
    assert response["result"]["isError"] is True, response
    assert response["result"]["structuredContent"] == {"code": "deadline"}, response


async def exercise_cancellation(process, slow, call, meta):
    await send(process, {"id": 8, "method": "tools/call", "params": slow})
    await send(process, {
        "method": "notifications/cancelled",
        "params": {**meta, "requestId": 8},
    })
    # The second slow request keeps the connection open past the cancelled
    # request's deadline. A stray result for 8 fails the response ID check.
    response = await request(process, 9, "tools/call", slow)
    assert response["result"]["structuredContent"] == {"code": "deadline"}, response
    response = await request(process, 10, "tools/call", call)
    assert response["result"]["isError"] is False, response


async def exercise_duplicate_key(process, call):
    frame = json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": call})
    frame = frame.replace('"id": "test_order-1"', r'"id": "test_order-1", "\u0069d": "other_order"')
    process.stdin.write(frame.encode() + b"\n")
    await send(process, {"id": 12, "method": "tools/call", "params": call})
    rejected = await receive(process)
    if rejected["id"] is None:
        assert rejected["error"]["code"] == -32700, rejected
        valid = await receive(process)
    else:
        valid = rejected
    assert valid["id"] == 12, valid
    assert valid["result"]["structuredContent"]["id"] == "test_order-1", valid


async def exercise(label, command, cwd, version):
    process = await asyncio.create_subprocess_exec(
        *command, cwd=cwd, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        if version == MODERN:
            meta = {"_meta": {PROTOCOL: MODERN, CAPABILITIES: {}}}
            discovery = await request(process, 1, "server/discover", meta)
            assert MODERN in discovery["result"]["supportedVersions"], discovery
            unsupported = {"_meta": {PROTOCOL: "2099-01-01", CAPABILITIES: {}}}
            assert "error" in await request(process, 2, "tools/list", unsupported)
        else:
            meta = {}
            initialization = await request(process, 1, "initialize", {
                "protocolVersion": LEGACY, "capabilities": {},
                "clientInfo": {"name": "alchemy-wire-check", "version": "1"},
            })
            assert initialization["result"]["protocolVersion"] == LEGACY, initialization
            await send(process, {"method": "notifications/initialized"})

        listing = await request(process, 3, "tools/list", meta)
        tools = listing["result"]["tools"]
        assert len(tools) == 1, listing
        advertised = {key: tools[0].get(key) for key in PROBE_TOOL}
        assert advertised == PROBE_TOOL, listing

        call = {**meta, "name": PROBE_TOOL["name"], "arguments": {"id": "test_order-1"}}
        Draft202012Validator(PROBE_TOOL["inputSchema"]).validate(call["arguments"])
        result = await request(process, 4, "tools/call", call, split=True)
        expected = {"id": "test_order-1", "revision": "probe_v1"}
        assert result["result"]["structuredContent"] == expected, result
        Draft202012Validator(PROBE_TOOL["outputSchema"]).validate(result["result"]["structuredContent"])
        assert json.loads(result["result"]["content"][0]["text"]) == expected, result

        marker = "synthetic_rejected_field"
        invalid = {**call, "arguments": {"id": "test_order-1", "extra": marker}}
        response = await request(process, 5, "tools/call", invalid)
        assert response.get("error", {}).get("code") == -32602, response
        assert marker not in json.dumps(response)

        process.stdin.write(b"{malformed_json\n")
        await send(process, {"id": 6, "method": "tools/call", "params": call})
        recovered = await receive(process)
        if recovered["id"] is None:
            assert recovered["error"]["code"] == -32700, recovered
            recovered = await receive(process)
        assert recovered["id"] == 6 and recovered["result"]["structuredContent"] == expected

        slow = {**call, "arguments": {"id": "test_deadline"}}
        await exercise_deadline(process, slow)
        await exercise_cancellation(process, slow, call, meta)
        await exercise_duplicate_key(process, call)

        frame = json.dumps({
            "jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": call,
        }).encode()
        process.stdin.write(frame.ljust(MAX_FRAME, b" ") + b"\n")
        await asyncio.wait_for(process.stdin.drain(), TIMEOUT)
        boundary = await receive(process)
        assert boundary["id"] == 13 and boundary["result"]["structuredContent"] == expected

        # A syntactically complete object still needs a newline to be a frame.
        tail = json.dumps({"jsonrpc": "2.0", "id": 14, "method": "tools/call", "params": call}).encode()
        if version == LEGACY:
            tail = tail.ljust(MAX_FRAME, b" ")
        process.stdin.write(tail)
        await asyncio.wait_for(process.stdin.drain(), TIMEOUT)
        process.stdin.close()
        remaining, stderr = await asyncio.wait_for(process.communicate(), TIMEOUT)
        assert process.returncode == 0, (label, version, process.returncode, stderr)
        assert not remaining and not stderr, (remaining, stderr)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    print(f"{label} {version}: lifecycle, call, duplicate-key rejection, deadline, cancellation and partial EOF passed")


async def exercise_frame_limit(label, command, cwd, delimiter):
    process = await asyncio.create_subprocess_exec(
        *command, cwd=cwd, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(b"x" * (MAX_FRAME + 1) + delimiter), TIMEOUT,
        )
        assert (process.returncode, stderr) == (1, b"probe_invalid_frame\n"), stderr
        assert stdout == b"", stdout
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    ending = "at newline" if delimiter else "at EOF"
    print(f"{label}: rejected an oversized frame {ending} with a bounded diagnostic")


async def main():
    servers = (
        ("Rust", [str(ROOT / "target/debug/alchemy-stdio-probe")], ROOT),
        ("Elixir", ["elixir", "--erl", "-noinput", "-S", "mix", "run", "--no-compile", "stdio.exs"],
         ROOT / "probes/elixir"),
    )
    for label, command, cwd in servers:
        for version in (MODERN, LEGACY):
            await exercise(label, command, cwd, version)
        for delimiter in (b"\n", b""):
            await exercise_frame_limit(label, command, cwd, delimiter)


if __name__ == "__main__":
    asyncio.run(main())
