"""Verify bounded register analyses and immutable explanations through Paradox."""

import asyncio
from contextlib import closing
from copy import deepcopy
from hashlib import file_digest
from itertools import permutations
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from test_paradox import LEGACY, MODERN, TOOLS, binary, call, cli, initialize_tools, records, start_probe


def operation(identifier, start, end, *, value=None, result=None, outcome="committed"):
    return {
        "op_id": identifier, "client_id": f"client_{identifier}", "key": "register",
        "action": "read" if value is None else "write", "value": value, "result": result,
        "start_tick": start, "end_tick": end, "outcome": outcome,
    }


def history(name, operations, complete=True):
    return {
        "artifact_id": f"history_{name}", "schema_version": 1, "kind": "history",
        "producer": "ackcident", "run_id": f"run_{name}",
        "payload": {"model": "register_v1", "operations": operations, "complete": complete},
    }


def cases():
    competing = [operation("a", 1, 4, value=1), operation("b", 2, 5, value=2),
                 operation("c", 6, 7, result=1)]
    renamed = deepcopy(competing)
    for op, name in zip(renamed, ("z", "y", "x"), strict=True):
        op.update(op_id=name, client_id=f"renamed_{name}")
    stale = [operation("a", 1, 2, value=5), operation("b", 3, 4, result=0)]
    return [
        (history("competing", competing), "satisfied", "legal_order", ["b", "a", "c"]),
        (history("permuted", list(reversed(competing))), "satisfied", "legal_order", ["b", "a", "c"]),
        (history("renamed", list(reversed(renamed))), "satisfied", "legal_order", ["y", "z", "x"]),
        (history("stale", stale), "violated", "no_legal_order", ["a", "b"]),
        (history("stale_permuted", list(reversed(stale))), "violated", "no_legal_order", ["a", "b"]),
        (history("overlap", [operation("a", 1, 4, value=5), operation("b", 2, 3, result=0)]),
         "satisfied", "legal_order", ["b", "a"]),
        (history("aborted", [operation("a", 1, 2, value=7, outcome="aborted")]),
         "satisfied", "legal_order", []),
        (history("unknown", [operation("a", 1, 2, outcome="unknown")]),
         "inconclusive", "unknown_outcome", []),
        (history("partial", stale, complete=False), "inconclusive", "incomplete_history", []),
    ]


def is_legal(order, committed):
    if len(order) != len(committed) or set(order) != set(committed):
        return False
    register = 0
    seen = set()
    for identifier in order:
        op = committed[identifier]
        if any(prior["end_tick"] < op["start_tick"] and predecessor not in seen
               for predecessor, prior in committed.items()):
            return False
        if op["action"] == "write":
            register = op["value"]
        elif op["result"] != register:
            return False
        seen.add(identifier)
    return True


def read_analysis(database, verdict):
    with closing(sqlite3.connect(database)) as connection:
        return connection.execute("""
            SELECT model, build_sha256, expanded_states, scratch_bytes, elapsed_ms
            FROM verdict_analyses JOIN verdict_timings USING (workspace, artifact_id)
            WHERE workspace = 'lab' AND artifact_id = ?
        """, (verdict,)).fetchone()


async def check_version(executable, build, version):
    with TemporaryDirectory(prefix="alchemy-paradox-beta-") as temporary:
        cwd = Path(temporary).resolve()
        state = cwd / "state"
        database = state / "artifacts.sqlite"
        invalid = history("invalid", [operation("a", 1, 2, result=2**31)])
        file = cwd / "input.json"
        file.write_text(json.dumps(invalid), encoding="utf8")
        cli(executable, cwd, "import", state, "lab", file, error="invalid_input")
        assert records(database, "histories") == records(database, "verdicts") == 0
        for source, verdict, reason, order in cases():
            file.write_text(json.dumps(source), encoding="utf8")
            assert cli(executable, cwd, "analyze", file) == {
                "model": "register_v1", "verdict": verdict, "reason": reason, "witness_op_ids": order,
            }
            cli(executable, cwd, "import", state, "lab", file)
            cli(executable, cwd, "grant", state, "lab", source["artifact_id"])

        analyzed = []
        async with start_probe([executable, "stdio", state, "lab"], cwd) as wire:
            meta = await initialize_tools(wire, version, TOOLS)
            await call(wire, meta, 4, "paradox_check", {"history_id": invalid["artifact_id"]},
                       "unavailable_reference")
            for index, (source, verdict, reason, order) in enumerate(cases()):
                history_id = source["artifact_id"]
                checked = await call(wire, meta, 5 + index * 2, "paradox_check", {"history_id": history_id})
                verdict_id = checked["verdict_id"]
                explanation = await call(wire, meta, 6 + index * 2, "paradox_explain", {"verdict_id": verdict_id})
                assert {key: explanation[key] for key in checked} == checked
                assert explanation["history_id"] == history_id and explanation["model"] == "register_v1"
                assert explanation["verification"] == "verify_register_history"
                assert (explanation["verdict"], explanation["reason"], explanation["witness_op_ids"]) == (
                    verdict, reason, order,
                )
                committed = {op["op_id"]: op for op in source["payload"]["operations"]
                             if op["outcome"] == "committed"}
                if verdict == "satisfied":
                    assert is_legal(order, committed)
                elif verdict == "violated":
                    assert not any(is_legal(candidate, committed) for candidate in permutations(committed))
                if history_id == "history_renamed":
                    original = {"z": "a", "y": "b", "x": "c"}
                    assert [original[identifier] for identifier in explanation["witness_op_ids"]] == ["b", "a", "c"]
                budget = explanation["budget"]
                assert read_analysis(database, verdict_id) == (
                    "register_v1", build, budget["expanded_states"], budget["scratch_bytes"], budget["elapsed_ms"],
                )
                if verdict == "inconclusive" or not committed:
                    assert budget["expanded_states"] == budget["scratch_bytes"] == 0
                else:
                    assert 0 < budget["expanded_states"] <= 100_000
                    assert 0 < budget["scratch_bytes"] <= 64 * 1024 * 1024
                analyzed.append({"history": source, "analysis": explanation})
            assert records(database, "verdicts") == records(database, "verdict_analyses") == len(analyzed)
            first = analyzed[0]["analysis"]
            cli(executable, cwd, "revoke", state, "lab", first["history_id"])
            await call(wire, meta, 5 + len(analyzed) * 2, "paradox_explain", {"verdict_id": first["verdict_id"]},
                       "unavailable_reference")
            assert await wire.finish() == (b"", b"") and wire.process.returncode == 0
        return {"protocol_version": version, "cases": analyzed, "wire": wire.events}


async def main():
    executable = binary()
    with executable.open("rb") as image:
        build = file_digest(image, "sha256").hexdigest()
    evidence = [await check_version(executable, build, version) for version in (MODERN, LEGACY)]
    destination = Path("dist/par-2-register.json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps({"build_sha256": build, "versions": evidence}, indent=2) + "\n",
                           encoding="utf8")
    print("Paradox register: nine histories passed CLI, two MCP versions, witness replay, lineage and revocation")


if __name__ == "__main__":
    asyncio.run(main())
