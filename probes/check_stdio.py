"""Exercise the test-only servers through stdio JSON-RPC."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]
PROBE_CONTRACT = (ROOT / "contracts/v1/probe-tool.json").read_bytes()
PROBE_TOOL = json.loads(PROBE_CONTRACT)
INPUT_CONTRACT = (ROOT / "contracts/v1/tool-inputs.json").read_bytes()
INPUTS = json.loads(INPUT_CONTRACT)
RESULT_CONTRACT = (ROOT / "contracts/v1/tool-results.json").read_bytes()
RESULTS = json.loads(RESULT_CONTRACT)
PROBE_TOOL["outputSchema"] = {
    "type": "object",
    "$defs": {"id": INPUTS["$defs"]["id"]},
    "oneOf": [PROBE_TOOL["outputSchema"], RESULTS["error"]],
}
MODERN = "2026-07-28"
LEGACY = "2025-11-25"
PROTOCOL = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
TIMEOUT = 10
MAX_FRAME = 1024 * 1024
INLINE_BYTES = 4096


class Wire:
    def __init__(self, process):
        self.process = process
        self.events = []

    def record(self, stream, data):
        event = {"stream": stream, "bytes": len(data), "sha256": sha256(data).hexdigest()}
        if len(data) <= INLINE_BYTES:
            try:
                event["text"] = data.decode("utf8")
            except UnicodeDecodeError:
                event["hex"] = data.hex()
        self.events.append(event)

    async def write(self, data):
        self.process.stdin.write(data)
        await asyncio.wait_for(self.process.stdin.drain(), TIMEOUT)
        self.record("stdin", data)

    async def send(self, frame, split=False):
        encoded = json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n"
        if split:
            await self.write(encoded[:5])
            encoded = encoded[5:]
        await self.write(encoded)

    async def receive(self):
        line = await asyncio.wait_for(self.process.stdout.readline(), TIMEOUT)
        assert line.endswith(b"\n"), "EOF while waiting for a complete probe response"
        response = json.loads(line)
        assert response["jsonrpc"] == "2.0", response
        assert ("result" in response) != ("error" in response), response
        self.record("stdout", line)
        return response

    async def request(self, request_id, method, params, *, split=False):
        await self.send({"id": request_id, "method": method, "params": params}, split)
        response = await self.receive()
        assert response["id"] == request_id, response
        return response

    async def diagnostic(self):
        line = await asyncio.wait_for(self.process.stderr.readline(), TIMEOUT)
        assert line.endswith(b"\n") and len(line) < 256, line
        self.record("stderr", line)
        return json.loads(line)

    async def finish(self, data=None):
        if data is None:
            self.process.stdin.close()
        else:
            self.record("stdin", data)
        self.events.append({"stream": "stdin", "eof": True})
        stdout, stderr = await asyncio.wait_for(self.process.communicate(data), TIMEOUT)
        if stdout:
            self.record("stdout", stdout)
        if stderr:
            self.record("stderr", stderr)
        return stdout, stderr


async def check_tool_failure(wire, response, code, retry):
    result = response["result"]
    assert result["isError"] is True, response
    body = result["structuredContent"]
    Draft202012Validator(PROBE_TOOL["outputSchema"]).validate(body)
    assert body["code"] == code and body["retry"] == retry, body
    assert re.fullmatch(r"[0-9a-f]{32}", body["correlation_id"]), body
    assert json.loads(result["content"][0]["text"]) == body, result
    assert await wire.diagnostic() == body, body
    return body["correlation_id"]


async def exercise_cancellation(wire, slow, call, meta):
    await wire.send({"id": 8, "method": "tools/call", "params": slow})
    await wire.send({
        "method": "notifications/cancelled",
        "params": {**meta, "requestId": 8},
    })
    # The second slow request keeps the connection open past the cancelled
    # request's deadline. A stray result for 8 fails the response ID check.
    response = await wire.request(9, "tools/call", slow)
    correlation = await check_tool_failure(wire, response, "deadline", "reconcile")
    response = await wire.request(10, "tools/call", call)
    assert response["result"]["isError"] is False, response
    return correlation


async def exercise_duplicate_key(wire, call):
    frame = json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": call})
    frame = frame.replace('"id": "test_order-1"', r'"id": "test_order-1", "\u0069d": "other_order"')
    await wire.write(frame.encode() + b"\n")
    await wire.send({"id": 12, "method": "tools/call", "params": call})
    rejected = await wire.receive()
    if rejected["id"] is None:
        assert rejected["error"]["code"] == -32700, rejected
        valid = await wire.receive()
    else:
        valid = rejected
    assert valid["id"] == 12, valid
    assert valid["result"]["structuredContent"]["id"] == "test_order-1", valid


async def exercise(label, command, cwd, version):
    process = await asyncio.create_subprocess_exec(
        *command, cwd=cwd, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    wire = Wire(process)
    try:
        if version == MODERN:
            meta = {"_meta": {PROTOCOL: MODERN, CAPABILITIES: {}}}
            discovery = await wire.request(1, "server/discover", meta)
            assert MODERN in discovery["result"]["supportedVersions"], discovery
            unsupported = {"_meta": {PROTOCOL: "2099-01-01", CAPABILITIES: {}}}
            assert "error" in await wire.request(2, "tools/list", unsupported)
        else:
            meta = {}
            initialization = await wire.request(1, "initialize", {
                "protocolVersion": LEGACY, "capabilities": {},
                "clientInfo": {"name": "alchemy-wire-check", "version": "1"},
            })
            assert initialization["result"]["protocolVersion"] == LEGACY, initialization
            await wire.send({"method": "notifications/initialized"})

        listing = await wire.request(3, "tools/list", meta)
        tools = listing["result"]["tools"]
        assert len(tools) == 1, listing
        advertised = {key: tools[0].get(key) for key in PROBE_TOOL}
        assert advertised == PROBE_TOOL, listing

        call = {**meta, "name": PROBE_TOOL["name"], "arguments": {"id": "test_order-1"}}
        Draft202012Validator(PROBE_TOOL["inputSchema"]).validate(call["arguments"])
        result = await wire.request(4, "tools/call", call, split=True)
        expected = {"id": "test_order-1", "revision": "probe_v1"}
        assert result["result"]["structuredContent"] == expected, result
        Draft202012Validator(PROBE_TOOL["outputSchema"]).validate(result["result"]["structuredContent"])
        assert json.loads(result["result"]["content"][0]["text"]) == expected, result

        marker = "synthetic_rejected_field"
        invalid = {**call, "arguments": {"id": "test_order-1", "extra": marker}}
        response = await wire.request(5, "tools/call", invalid)
        assert marker not in json.dumps(response)
        rejected = await check_tool_failure(wire, response, "invalid_input", "correct_request")

        await wire.write(b"{malformed_json\n")
        await wire.send({"id": 6, "method": "tools/call", "params": call})
        recovered = await wire.receive()
        if recovered["id"] is None:
            assert recovered["error"]["code"] == -32700, recovered
            recovered = await wire.receive()
        assert recovered["id"] == 6 and recovered["result"]["structuredContent"] == expected

        slow = {**call, "arguments": {"id": "test_deadline"}}
        response = await wire.request(7, "tools/call", slow)
        deadline = await check_tool_failure(wire, response, "deadline", "reconcile")
        later = await exercise_cancellation(wire, slow, call, meta)
        assert len({rejected, deadline, later}) == 3
        await exercise_duplicate_key(wire, call)
        unsupported_tool = await wire.request(15, "tools/call", {**call, "name": "missing_probe"})
        assert unsupported_tool.get("error", {}).get("code") == -32602, unsupported_tool

        frame = json.dumps({
            "jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": call,
        }).encode()
        await wire.write(frame.ljust(MAX_FRAME, b" ") + b"\n")
        boundary = await wire.receive()
        assert boundary["id"] == 13 and boundary["result"]["structuredContent"] == expected

        # A syntactically complete object still needs a newline to be a frame.
        tail = json.dumps({"jsonrpc": "2.0", "id": 14, "method": "tools/call", "params": call}).encode()
        if version == LEGACY:
            tail = tail.ljust(MAX_FRAME, b" ")
        await wire.write(tail)
        remaining, stderr = await wire.finish()
        assert process.returncode == 0, (label, version, process.returncode, stderr)
        assert not remaining and not stderr, (remaining, stderr)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    print(f"{label} {version}: lifecycle, calls, redacted errors, cancellation and partial EOF passed")
    return {"server": label, "protocol_version": version, "exit_code": process.returncode, "events": wire.events}


async def exercise_frame_limit(label, command, cwd, delimiter):
    process = await asyncio.create_subprocess_exec(
        *command, cwd=cwd, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    wire = Wire(process)
    try:
        stdout, stderr = await wire.finish(b"x" * (MAX_FRAME + 1) + delimiter)
        assert (process.returncode, stderr) == (1, b"probe_invalid_frame\n"), stderr
        assert stdout == b"", stdout
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    ending = "at newline" if delimiter else "at EOF"
    print(f"{label}: rejected an oversized frame {ending} with a bounded diagnostic")
    return {
        "server": label, "case": "oversized_frame", "newline": bool(delimiter),
        "exit_code": process.returncode, "events": wire.events,
    }


async def main():
    servers = (
        ("Rust", [str(ROOT / "target/debug/alchemy-stdio-probe")], ROOT),
        ("Elixir", ["elixir", "--erl", "-noinput", "-S", "mix", "run", "--no-compile", "stdio.exs"],
         ROOT / "probes/elixir"),
    )
    cases = []
    for label, command, cwd in servers:
        for version in (MODERN, LEGACY):
            cases.append(await exercise(label, command, cwd, version))
        for delimiter in (b"\n", b""):
            cases.append(await exercise_frame_limit(label, command, cwd, delimiter))
    return cases


def export_transcript(path, cases):
    report = {
        "transcript_version": 1,
        "client": "python-wire-check",
        "contract_sha256": sha256(PROBE_CONTRACT).hexdigest(),
        "input_contract_sha256": sha256(INPUT_CONTRACT).hexdigest(),
        "result_contract_sha256": sha256(RESULT_CONTRACT).hexdigest(),
        "cases": cases,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as directory:
        pending = Path(directory) / path.name
        pending.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf8")
        pending.replace(path)
    print(f"Wrote test probe transcripts to {path}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcript", type=Path, help="Save the verified synthetic exchanges as JSON")
    args = parser.parse_args()
    cases = asyncio.run(main())
    if args.transcript:
        export_transcript(args.transcript, cases)
