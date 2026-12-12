"""Exercise the real Paradox server and compare witnesses with the offline checker."""

import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from test_ackcident import (
    LEGACY, MODERN, PRODUCT_TOOLS, ROOT, binary as ackcident_binary, check_tool_failure,
    check_version as live_ackcident, initialize_tools, records, start_probe,
)
from check_fixture_data import scan
from jsonschema import Draft202012Validator


TOOLS = {name: PRODUCT_TOOLS[name] for name in ("paradox_check", "paradox_explain")}
MODEL = "reservation_once_v1"


def fixtures():
    source = ROOT / "examples/paradox/reservation-cases.json"
    data = source.read_bytes()
    scan(data, source.name)
    for case in json.loads(data)["cases"]:
        label = case["name"]
        operations = [
            {"op_id": f"op_{number}", "client_id": f"worker_{number}", "key": order,
             "action": "reserve", "start_tick": 2 * number - 1, "end_tick": 2 * number,
             "outcome": outcome, "result": effect}
            for number, (order, outcome, effect) in enumerate(case["attempts"], start=1)
        ]
        yield {
            "schema_version": 1, "kind": "history", "producer": "ackcident",
            "artifact_id": f"history_{label}", "run_id": f"run_{label}",
            "payload": {"model": MODEL, "complete": case["complete"], "operations": operations},
        }, case["expected"]


def binary():
    metadata = subprocess.check_output(
        ["cargo", "metadata", "--locked", "--no-deps", "--format-version", "1"], cwd=ROOT,
    )
    return Path(json.loads(metadata)["target_directory"]) / "debug/paradox"


def cli(executable, cwd, *args, error=None):
    result = subprocess.run([executable, *args], capture_output=True, cwd=cwd, timeout=5)
    if error is None:
        assert result.returncode == 0 and not result.stderr, result
        return json.loads(result.stdout)
    assert result.returncode == 1 and not result.stdout, result
    assert json.loads(result.stderr)["code"] == error


def test_malformed(executable, cwd, state, history):
    cases = []
    for path, value, error in (
        (("schema_version",), 2, "unsupported_schema"),
        (("payload", "model"), "register_v1", "invalid_input"),
        (("payload", "operations", 1, "op_id"), "op_1", "invalid_input"),
        (("payload", "operations", 1, "end_tick"), 2**53, "invalid_input"),
        (("payload", "operations", 1, "action"), "refund", "invalid_input"),
        (("payload", "operations", 1, "outcome"), "unknown", "invalid_input"),
    ):
        case = deepcopy(history)
        node = case
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
        cases.append((case, error))
    overlap = deepcopy(history)
    first, second = overlap["payload"]["operations"]
    first["end_tick"], second["start_tick"], second["client_id"] = 3, 2, first["client_id"]
    cases.append((overlap, "invalid_input"))
    for index, (case, error) in enumerate(cases):
        file = cwd / f"malformed_{index}.json"
        file.write_text(json.dumps(case), encoding="utf8")
        cli(executable, cwd, "import", state, "lab", file, error=error)
    assert records(state / "artifacts.sqlite", "verdicts") == 0
    assert records(state / "artifacts.sqlite", "histories") == 0


async def call(wire, meta, number, name, args, error=None):
    response = await wire.request(number, "tools/call", {**meta, "name": name, "arguments": args})
    if error is not None:
        await check_tool_failure(wire, response, error, "resolve_reference" if error == "unavailable_reference"
                                 else "correct_request")
        return None
    result = response["result"]
    assert result["isError"] is False, result
    value = result["structuredContent"]
    Draft202012Validator(TOOLS[name]["outputSchema"]).validate(value)
    assert json.loads(result["content"][0]["text"]) == value
    return value


async def check_and_explain(wire, meta, number, history, expected):
    identifier = history["artifact_id"]
    checked = await call(wire, meta, number, "paradox_check", {"history_id": identifier})
    explained = await call(wire, meta, number + 1, "paradox_explain", {"verdict_id": checked["verdict_id"]})
    assert {key: explained[key] for key in checked} == checked
    assert explained["history_id"] == identifier and explained["model"] == MODEL
    assert [explained["verdict"], explained["reason"], explained["witness_op_ids"]] == expected
    if explained["witness_op_ids"]:
        attempts = {op["op_id"]: op for op in history["payload"]["operations"]}
        witness = [attempts[identifier] for identifier in explained["witness_op_ids"]]
        assert len(witness) == 2 and witness[0]["key"] == witness[1]["key"]
        assert all(op["outcome"] == "committed" and op["result"] == 1 for op in witness)
    return explained


async def check_fixtures(executable, version):
    with TemporaryDirectory(prefix="alchemy-paradox-") as temporary:
        cwd = Path(temporary).resolve()
        state = cwd / "state"
        histories = list(fixtures())
        test_malformed(executable, cwd, state, histories[0][0])
        for history, expected in histories:
            fixture = cwd / f"{history['artifact_id']}.json"
            fixture.write_text(json.dumps(history), encoding="utf8")
            result = cli(executable, cwd, "analyze", fixture)
            assert [result["verdict"], result["reason"], result["witness_op_ids"]] == expected
            cli(executable, cwd, "import", state, "lab", fixture)
            cli(executable, cwd, "grant", state, "lab", history["artifact_id"])

        async with start_probe([executable, "stdio", state, "other"], cwd) as foreign:
            meta = await initialize_tools(foreign, version, TOOLS)
            await call(foreign, meta, 4, "paradox_check", {"history_id": histories[0][0]["artifact_id"]},
                       "unavailable_reference")
            assert await foreign.finish() == (b"", b"")

        async with start_probe([executable, "stdio", state, "lab"], cwd) as wire:
            meta = await initialize_tools(wire, version, TOOLS)
            await call(wire, meta, 4, "paradox_check", {"history_id": "../synthetic.json"}, "invalid_input")
            verdicts = []
            for index, (history, expected) in enumerate(histories):
                verdicts.append(await check_and_explain(wire, meta, 5 + index * 2, history, expected))
            assert records(state / "artifacts.sqlite", "verdicts") == len(histories)
            cli(executable, cwd, "revoke", state, "lab", histories[0][0]["artifact_id"])
            await call(wire, meta, 5 + len(histories) * 2, "paradox_explain",
                       {"verdict_id": verdicts[0]["verdict_id"]}, "unavailable_reference")
            assert await wire.finish() == (b"", b"") and wire.process.returncode == 0
        return {"protocol_version": version, "verdicts": verdicts, "wire": wire.events}


async def check_live(executable, cwd, state, version, duplicate, unknown):
    verdicts = []
    async with start_probe([executable, "stdio", state, "lab"], cwd) as wire:
        meta = await initialize_tools(wire, version, TOOLS)
        for number, (evidence, expected) in enumerate((
            (duplicate, ["violated", "duplicate_effect", ["op_1", "op_2"]]),
            (unknown, ["inconclusive", "incomplete_history", []]),
        )):
            cli(executable, cwd, "grant", state, "lab", evidence["artifact_id"])
            verdicts.append(await check_and_explain(wire, meta, 4 + number * 2, evidence, expected))
        assert await wire.finish() == (b"", b"") and wire.process.returncode == 0
    return {"verdicts": verdicts, "wire": wire.events}


async def check(output, live):
    executable = binary()
    cases = []
    for version in (MODERN, LEGACY):
        cases.append(await check_fixtures(executable, version))
        print(f"Paradox {version}: seven CLI and MCP verdicts, invalid inputs and revocation passed")
    if output is not None:
        output.mkdir(parents=True, exist_ok=True)
        (output / "par-1-wire.json").write_text(json.dumps({"cases": cases}, indent=2) + "\n", encoding="utf8")
    if live:
        async def handoff(cwd, state, version, duplicate, unknown):
            return await check_live(executable, cwd, state, version, duplicate, unknown)

        trials = [await live_ackcident(ackcident_binary(), version, handoff) for version in (MODERN, LEGACY)]
        if output is not None:
            (output / "m2-ack-par.json").write_text(json.dumps({"cases": trials}, indent=2) + "\n", encoding="utf8")
        print("ACKcident and Paradox: two independently counted effects, two cited attempts and an inconclusive control")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Report directory")
    parser.add_argument("--live", action="store_true", help="Also test the live ACKcident handoff")
    args = parser.parse_args()
    asyncio.run(check(args.output, args.live))
