"""Exercise the test-only servers through stdio JSON-RPC."""

import asyncio
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODERN = "2026-07-28"
LEGACY = "2025-11-25"
PROTOCOL = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
TIMEOUT = 10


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


async def exercise_rust_cancellation(process, slow, call, meta):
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
    print("Rust request cancellation and subsequent call passed")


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
        assert [tool["name"] for tool in tools] == ["alchemy_probe"], listing
        for schema in ("inputSchema", "outputSchema"):
            assert tools[0][schema]["additionalProperties"] is False, listing

        call = {**meta, "name": "alchemy_probe", "arguments": {"id": "test_order-1"}}
        result = await request(process, 4, "tools/call", call, split=True)
        expected = {"id": "test_order-1", "revision": "probe_v1"}
        assert result["result"]["structuredContent"] == expected, result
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
        if label == "Rust":
            await exercise_rust_cancellation(process, slow, call, meta)
        else:
            response = await request(process, 10, "tools/call", call)
            assert response["result"]["structuredContent"] == expected, response

        process.stdin.close()
        remaining, stderr = await asyncio.wait_for(process.communicate(), TIMEOUT)
        assert process.returncode == 0, (label, version, process.returncode, stderr)
        assert not remaining and not stderr, (remaining, stderr)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    print(f"{label} {version}: lifecycle, list, call, rejection, deadline and EOF passed")


async def main():
    servers = (
        ("Rust", [str(ROOT / "target/debug/alchemy-stdio-probe")], ROOT),
        ("Elixir", ["mix", "run", "--no-compile", "stdio.exs"], ROOT / "probes/elixir"),
    )
    for label, command, cwd in servers:
        for version in (MODERN, LEGACY):
            await exercise(label, command, cwd, version)


if __name__ == "__main__":
    asyncio.run(main())
