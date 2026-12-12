"""Exercise the test-only servers through stdio JSON-RPC."""

import argparse
import asyncio
from contextlib import asynccontextmanager, closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]
PROBE_CONTRACT = (ROOT / "contracts/v1/probe-tool.json").read_bytes()
RESERVATION_CONTRACT = (ROOT / "contracts/v1/reservation-probe.json").read_bytes()
INPUT_CONTRACT = (ROOT / "contracts/v1/tool-inputs.json").read_bytes()
INPUTS = json.loads(INPUT_CONTRACT)
RESULT_CONTRACT = (ROOT / "contracts/v1/tool-results.json").read_bytes()
RESULTS = json.loads(RESULT_CONTRACT)
INPUT_EXAMPLES = (ROOT / "contracts/v1/tool-input-examples.json").read_bytes()
RESULT_EXAMPLES = (ROOT / "contracts/v1/tool-result-examples.json").read_bytes()
ERROR_DEFS = {"id": INPUTS["$defs"]["id"]}
ERROR_VALIDATOR = Draft202012Validator({**RESULTS["error"], "$defs": ERROR_DEFS})


def advertised_tool(contract):
    tool = json.loads(contract)
    tool["outputSchema"] = {
        "type": "object",
        "$defs": ERROR_DEFS,
        "oneOf": [tool["outputSchema"], RESULTS["error"]],
    }
    return tool


PROBE_TOOL = advertised_tool(PROBE_CONTRACT)
RESERVATION_TOOL = advertised_tool(RESERVATION_CONTRACT)
PRODUCT_TOOLS = {
    name: {
        "name": name,
        "inputSchema": {**schema, "$defs": INPUTS["$defs"]},
        "outputSchema": {
            "type": "object",
            "$defs": {**INPUTS["$defs"], **RESULTS["$defs"]},
            "oneOf": [RESULTS["tools"][name], RESULTS["error"]],
        },
    }
    for name, schema in INPUTS["tools"].items()
}
MODERN = "2026-07-28"
LEGACY = "2025-11-25"
PROTOCOL = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
CLIENT = {"name": "alchemy-wire-check", "version": "1"}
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

    async def discard_reply(self):
        line = await asyncio.wait_for(self.process.stdout.readline(), TIMEOUT)
        assert line.endswith(b"\n"), "EOF before the reply could be discarded"
        self.events.append({
            "stream": "stdout", "bytes": len(line), "sha256": sha256(line).hexdigest(),
            "discarded": True,
        })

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
    ERROR_VALIDATOR.validate(body)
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


@asynccontextmanager
async def start_probe(command, cwd, *, env=None):
    process = await asyncio.create_subprocess_exec(
        *command, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=MAX_FRAME + 1,
    )
    try:
        yield Wire(process)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def initialize_tools(wire, version, expected):
    if version == MODERN:
        meta = {"_meta": {PROTOCOL: MODERN, CLIENT_INFO: CLIENT, CAPABILITIES: {}}}
        discovery = await wire.request(1, "server/discover", meta)
        assert MODERN in discovery["result"]["supportedVersions"], discovery
        unsupported = {"_meta": {**meta["_meta"], PROTOCOL: "2099-01-01"}}
        assert "error" in await wire.request(2, "tools/list", unsupported)
    else:
        meta = {}
        initialization = await wire.request(1, "initialize", {
            "protocolVersion": LEGACY, "capabilities": {},
            "clientInfo": CLIENT,
        })
        assert initialization["result"]["protocolVersion"] == LEGACY, initialization
        await wire.send({"method": "notifications/initialized"})

    listing = await wire.request(3, "tools/list", meta)
    tools = listing["result"]["tools"]
    assert [tool["name"] for tool in tools] == sorted(expected), [tool["name"] for tool in tools]
    assert "nextCursor" not in listing["result"]
    for tool in tools:
        declared = expected[tool["name"]]
        assert {key: tool.get(key) for key in declared} == declared, tool["name"]
    return meta


async def exercise(label, command, cwd, version):
    async with start_probe(command, cwd) as wire:
        meta = await initialize_tools(wire, version, {PROBE_TOOL["name"]: PROBE_TOOL})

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
        assert wire.process.returncode == 0, (label, version, wire.process.returncode, stderr)
        assert not remaining and not stderr, (remaining, stderr)
    print(f"{label} {version}: lifecycle, calls, redacted errors, cancellation and partial EOF passed")
    return {"server": label, "protocol_version": version, "exit_code": wire.process.returncode, "events": wire.events}


async def exercise_frame_limit(label, command, cwd, delimiter):
    async with start_probe(command, cwd) as wire:
        stdout, stderr = await wire.finish(b"x" * (MAX_FRAME + 1) + delimiter)
        assert (wire.process.returncode, stderr) == (1, b"probe_invalid_frame\n"), stderr
        assert stdout == b"", stdout
    ending = "at newline" if delimiter else "at EOF"
    print(f"{label}: rejected an oversized frame {ending} with a bounded diagnostic")
    return {
        "server": label, "case": "oversized_frame", "newline": bool(delimiter),
        "exit_code": wire.process.returncode, "events": wire.events,
    }


async def exercise_legacy_version_fallback(label, command, cwd):
    offered = "2099-01-01"
    async with start_probe(command, cwd) as wire:
        response = await wire.request(1, "initialize", {
            "protocolVersion": offered,
            "capabilities": {},
            "clientInfo": CLIENT,
        })
        assert response["result"]["protocolVersion"] == LEGACY, response
        # This client offered one unsupported revision and closes before initialization finishes.
        assert await wire.finish() == (b"", b"")
        assert wire.process.returncode == 0
    print(f"{label}: offered {LEGACY} after an unsupported legacy initialization")
    return {
        "server": label, "case": "legacy_version_fallback", "offered": offered,
        "protocol_version": LEGACY, "exit_code": wire.process.returncode, "events": wire.events,
    }


def reservation_snapshot(path):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as ledger:
        effects, effect_id, units, requests = ledger.execute(
            "SELECT COUNT(*), MIN(id), MIN(units), (SELECT COUNT(*) FROM reservation_requests) "
            "FROM reservation_effects"
        ).fetchone()
    return {"effects": effects, "effect_id": str(effect_id), "units": units, "requests": requests}


async def exercise_reservation_recovery(command, version):
    with TemporaryDirectory(prefix="alchemy-reservation-probe-") as directory:
        cwd = Path(directory).resolve()
        database = cwd / "ledger.sqlite"
        command = [*command, "--reservation-ledger", database.name]
        arguments = {"request_key": "test_reserve_1", "order_id": "test_order_1", "units": 2}
        tool = RESERVATION_TOOL["name"]
        Draft202012Validator(RESERVATION_TOOL["inputSchema"]).validate(arguments)

        async with start_probe(command, cwd) as first:
            meta = await initialize_tools(first, version, {tool: RESERVATION_TOOL})
            await first.send({"id": 4, "method": "tools/call", "params": {
                **meta, "name": tool, "arguments": arguments,
            }})
            # The transport drains the frame without handing a result to the client.
            await first.discard_reply()
            assert await first.finish() == (b"", b"")
            assert first.process.returncode == 0

        committed = reservation_snapshot(database)
        assert committed["effects"] == committed["requests"] == 1, committed
        assert committed["units"] == 2, committed

        async with start_probe(command, cwd) as retry:
            meta = await initialize_tools(retry, version, {tool: RESERVATION_TOOL})
            replay = {**meta, "name": tool, "arguments": {
                "order_id": arguments["order_id"], "units": 2.0, "request_key": arguments["request_key"],
            }}
            result = (await retry.request(4, "tools/call", replay))["result"]
            assert result["isError"] is False, result
            body = result["structuredContent"]
            assert body == {"effect_id": committed["effect_id"], "replayed": True}, result
            Draft202012Validator(RESERVATION_TOOL["outputSchema"]).validate(body)
            assert json.loads(result["content"][0]["text"]) == body

            marker = "synthetic_conflicting_order"
            changed = {**replay, "arguments": {**arguments, "order_id": marker}}
            response = await retry.request(5, "tools/call", changed)
            assert marker not in json.dumps(response)
            await check_tool_failure(retry, response, "conflict", "reconcile")

            extra_path = database.with_name("client-selected.sqlite")
            invalid = {**replay, "arguments": {**arguments, "database_path": extra_path.name}}
            response = await retry.request(6, "tools/call", invalid)
            await check_tool_failure(retry, response, "invalid_input", "correct_request")
            assert not extra_path.exists()
            fractional = {**replay, "arguments": {**arguments, "units": 2.5}}
            response = await retry.request(7, "tools/call", fractional)
            await check_tool_failure(retry, response, "invalid_input", "correct_request")

            fresh = {**replay, "arguments": {**arguments, "request_key": "test_reserve_2"}}
            response = await retry.request(8, "tools/call", fresh)
            await check_tool_failure(retry, response, "busy", "backoff")
            assert await retry.finish() == (b"", b"")
            assert retry.process.returncode == 0
        assert reservation_snapshot(database) == committed

    print(f"Rust {version}: discarded reply, replay, conflict and one durable reservation passed")
    return {
        "server": "Rust", "protocol_version": version, "case": "reservation_recovery",
        "connections": [
            {"events": wire.events, "exit_code": wire.process.returncode} for wire in (first, retry)
        ],
        "ledger_snapshot": committed,
    }


async def exercise_tool_fixtures(label, command, cwd, version):
    inputs = json.loads(INPUT_EXAMPLES)
    results = json.loads(RESULT_EXAMPLES)["tools"]
    cases = []
    for row in range(max(map(len, results.values()))):
        async with start_probe([*command, "--tool-fixtures", str(row)], cwd) as wire:
            meta = await initialize_tools(wire, version, PRODUCT_TOOLS)
            next_id = 4
            for name, examples in sorted(results.items()):
                if row >= len(examples):
                    continue
                expected = examples[row]
                schema = PRODUCT_TOOLS[name]
                # The first profile exercises every argument example. Later
                # profiles replay each additional result using a named argument.
                arguments_to_check = inputs[name] if row == 0 else inputs[name][:1]
                for arguments in arguments_to_check:
                    Draft202012Validator(schema["inputSchema"]).validate(arguments)
                    response = await wire.request(next_id, "tools/call", {
                        **meta, "name": name, "arguments": arguments,
                    })
                    next_id += 1
                    result = response["result"]
                    assert result["isError"] is False, (name, row, version)
                    assert result["structuredContent"] == expected, (name, row, version)
                    text = result["content"][0]["text"]
                    assert json.loads(text) == expected, (name, row, version)
                    size_limit = (8 if name == "ackcident_export_regression" else 16) * 1024
                    assert len(text.encode("utf8")) <= size_limit, (name, row, version)
                    Draft202012Validator(schema["outputSchema"]).validate(result["structuredContent"])

                if row == 0:
                    marker = "synthetic_catalog_rejected_field"
                    response = await wire.request(next_id, "tools/call", {
                        **meta, "name": name, "arguments": {**inputs[name][0], "unexpected": marker},
                    })
                    next_id += 1
                    assert marker not in json.dumps(response), (name, version)
                    await check_tool_failure(wire, response, "invalid_input", "correct_request")

            assert await wire.finish() == (b"", b"")
            assert wire.process.returncode == 0
            cases.append({"result_row": row, "exit_code": wire.process.returncode, "events": wire.events})

    print(f"{label} {version}: {len(PRODUCT_TOOLS)} catalog tools, "
          f"{sum(map(len, inputs.values()))} input examples and "
          f"{sum(map(len, results.values()))} result examples passed")
    return {"server": label, "protocol_version": version, "case": "tool_catalog", "connections": cases}


async def main():
    rust = [str(ROOT / "target/debug/alchemy-stdio-probe")]
    servers = (
        ("Rust", rust, ROOT),
        ("Elixir", ["elixir", "--erl", "-noinput", "-S", "mix", "run", "--no-compile", "stdio.exs"],
         ROOT / "probes/elixir"),
    )
    cases = []
    for label, command, cwd in servers:
        for version in (MODERN, LEGACY):
            cases.append(await exercise(label, command, cwd, version))
        for delimiter in (b"\n", b""):
            cases.append(await exercise_frame_limit(label, command, cwd, delimiter))
        cases.append(await exercise_legacy_version_fallback(label, command, cwd))
        for version in (MODERN, LEGACY):
            cases.append(await exercise_tool_fixtures(label, command, cwd, version))
    for version in (MODERN, LEGACY):
        cases.append(await exercise_reservation_recovery(rust, version))
    return cases


def export_transcript(path, cases):
    report = {
        "transcript_version": 1,
        "client": "python-wire-check",
        "contract_sha256": sha256(PROBE_CONTRACT).hexdigest(),
        "reservation_contract_sha256": sha256(RESERVATION_CONTRACT).hexdigest(),
        "input_contract_sha256": sha256(INPUT_CONTRACT).hexdigest(),
        "result_contract_sha256": sha256(RESULT_CONTRACT).hexdigest(),
        "input_examples_sha256": sha256(INPUT_EXAMPLES).hexdigest(),
        "result_examples_sha256": sha256(RESULT_EXAMPLES).hexdigest(),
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
