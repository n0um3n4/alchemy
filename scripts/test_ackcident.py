"""Verify the standalone ACKcident CLI and stdio server against a disposable lab."""

import argparse
import asyncio
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from disposable_postgres import disposable_postgres
from test_ack_lab import LAB, ROOT, counts

sys.path.insert(0, str(ROOT / "probes"))
from check_stdio import (LEGACY, MODERN, PRODUCT_TOOLS, check_tool_failure, initialize_tools,
                         start_probe)
from jsonschema import Draft202012Validator


TOOLS = {name: schema for name, schema in PRODUCT_TOOLS.items() if name in (
    "ackcident_cancel", "ackcident_list_scenarios", "ackcident_replay", "ackcident_run", "ackcident_status",
    "ackcident_minimize", "ackcident_export_regression",
)}
REQUEST = {"scenario": "worker_crash_after_commit", "variant": "naive", "seed": 7, "request_key": "run_1"}


def binary():
    metadata = subprocess.check_output(
        ["cargo", "metadata", "--locked", "--no-deps", "--format-version", "1"], cwd=ROOT,
    )
    return Path(json.loads(metadata)["target_directory"]) / "debug/ackcident"


async def success(wire, meta, request_id, name, args):
    response = await wire.request(request_id, "tools/call", {**meta, "name": name, "arguments": args})
    return checked_success(name, response["result"])


def checked_success(name, result):
    assert not result["isError"], result
    content = result["structuredContent"]
    Draft202012Validator(TOOLS[name]["outputSchema"]).validate(content)
    assert json.loads(result["content"][0]["text"]) == content
    return content


async def denied(wire, meta, request_id, args, code, retry, *, tool="ackcident_run"):
    response = await wire.request(request_id, "tools/call", {
        **meta, "name": tool, "arguments": args,
    })
    await check_tool_failure(wire, response, code, retry)


def records(path, table):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def read_artifact(path, table, artifact_id, workspace="lab"):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        stored, digest = conn.execute(
            f"SELECT bytes, digest FROM {table} WHERE workspace = ? AND artifact_id = ?",
            (workspace, artifact_id),
        ).fetchone()
    assert hashlib.sha256(stored).digest() == digest
    return json.loads(stored)


async def finished(wire, meta, last_request, run_id):
    request_id = last_request + 1
    busy = 0
    while True:
        response = await wire.request(request_id, "tools/call", {
            **meta, "name": "ackcident_status", "arguments": {"run_id": run_id},
        })
        result = response["result"]
        if result["isError"]:
            await check_tool_failure(wire, response, "busy", "backoff")
            busy += 1
            assert busy <= 4, "ACKcident status remained busy for five consecutive polls"
        else:
            status = checked_success("ackcident_status", result)
            busy = 0
            if status["state"] in ("completed", "failed", "cancelled"):
                return request_id, status
        request_id += 1
        await asyncio.sleep(0.05)


async def check_version(executable, version, examine=None):
    with TemporaryDirectory(prefix="alchemy-ackcident-") as work, disposable_postgres() as cluster:
        cwd = Path(work).resolve()
        state = cwd / "state"
        command = [executable, "stdio", state, "lab"]
        cluster.sql((LAB / "priv/lab.sql").read_text(encoding="utf8"))

        async with start_probe(command, cwd) as disabled:
            meta = await initialize_tools(disabled, version, TOOLS)
            await denied(disabled, meta, 4, REQUEST, "unavailable_reference", "resolve_reference")
            assert records(state / "runs.sqlite", "runs") == 0
            assert await disabled.finish() == (b"", b"") and disabled.process.returncode == 0

        command += ["--lab", LAB / "ackcident_lab", cluster.socket]
        async with start_probe(command, cwd) as wire:
            meta = await initialize_tools(wire, version, TOOLS)
            listing = await success(wire, meta, 4, "ackcident_list_scenarios", {})
            assert [row["scenario"] for row in listing["scenarios"]] == [
                "no_fault", "worker_crash_before_commit", "worker_crash_after_commit",
                "worker_crash_after_ack", "worker_crash_before_and_after_commit",
            ]
            await denied(wire, meta, 5, {**REQUEST, "target": "synthetic_rejected_target"},
                         "invalid_input", "correct_request")
            await denied(wire, meta, 6, {**REQUEST, "backend": "rabbitmq"},
                         "unavailable_reference", "resolve_reference")
            assert records(state / "runs.sqlite", "runs") == 0
            assert cluster.sql("SELECT count(*) FROM ackcident_lab.deliveries;") == "0"
            admitted = await success(wire, meta, 7, "ackcident_run", REQUEST)
            assert admitted["state"] == "admitted"
            run_id = admitted["run_id"]
            replay = await success(wire, meta, 8, "ackcident_run", {**REQUEST, "seed": 7.0, "backend": "otp"})
            assert replay["run_id"] == run_id
            await denied(wire, meta, 9, {**REQUEST, "seed": 8}, "conflict", "reconcile")
            request_id, status = await asyncio.wait_for(finished(wire, meta, 9, run_id), 35)
            assert status["state"] == "completed" and status["attempt_count"] == 2, status
            late_cancel = await success(wire, meta, request_id + 1, "ackcident_cancel", {"run_id": run_id})
            assert late_cancel == {"run_id": run_id, "state": "completed"}
            request_id += 1
            assert records(state / "runs.sqlite", "runs") == 1
            rows = counts(cluster, run_id)
            assert rows == {"deliveries": 1, "attempts": 2, "effects": 2, "acknowledgements": 1}

            artifacts = state / "artifacts.sqlite"
            history = read_artifact(artifacts, "histories", status["history_id"])
            trace = read_artifact(artifacts, "failure_traces", status["trace_id"])
            validator = Draft202012Validator(json.loads(
                (ROOT / "contracts/v1/duplication.schema.json").read_bytes()
            ))
            for artifact, fixture in ((history, "art_history"), (trace, "art_source")):
                validator.validate(artifact)
                expected = json.loads((ROOT / f"examples/duplication/{fixture}.json").read_bytes())
                assert artifact["payload"] == expected["payload"]
                assert artifact["run_id"] == run_id

            replay_args = {"run_id": run_id, "variant": "idempotent", "request_key": "saved_replay"}
            fresh = await success(wire, meta, request_id + 1, "ackcident_replay", replay_args)
            assert fresh["run_id"] != run_id
            request_id, replayed = await asyncio.wait_for(
                finished(wire, meta, request_id + 1, fresh["run_id"]), 35
            )
            assert replayed["state"] == "completed"
            replay_counts = counts(cluster, fresh["run_id"])
            assert replay_counts == {"deliveries": 1, "attempts": 2, "effects": 1, "acknowledgements": 1}
            same = await success(wire, meta, request_id + 1, "ackcident_replay", replay_args)
            assert same["run_id"] == fresh["run_id"]
            with closing(sqlite3.connect(state / "runs.sqlite")) as connection, connection:
                query = "SELECT recipe FROM run_recipes WHERE workspace = 'lab' AND run_id = ?"
                original = json.loads(connection.execute(query, (run_id,)).fetchone()[0])
                saved = json.loads(connection.execute(query, (fresh["run_id"],)).fetchone()[0])
                expected = {**original["schedule"], "variant": "idempotent"}
                assert saved["schedule"] == expected and saved["replay_of"] == run_id
                for field in ("revision", "fixture_sha256", "worker_sha256"):
                    assert saved[field] == original[field]
                corrupt = json.dumps({**original, "fixture_sha256": "0" * 64}).encode()
                connection.execute("UPDATE run_recipes SET recipe = ? WHERE run_id = ?", (corrupt, run_id))
            await denied(wire, meta, request_id + 2, {**replay_args, "request_key": "edited_fixture"},
                         "unsupported_schema", "correct_request", tool="ackcident_replay")
            assert records(state / "runs.sqlite", "runs") == 2
            request_id += 2

            cluster.sql("REVOKE SELECT ON ackcident_lab.attempt_audit FROM ackcident_observer;")
            uncertain = await success(wire, meta, request_id + 1, "ackcident_run", {
                **REQUEST, "request_key": "uncertain_run",
            })
            _, failed = await asyncio.wait_for(finished(wire, meta, request_id + 1, uncertain["run_id"]), 35)
            assert failed["state"] == "failed" and failed["attempt_count"] == 1, failed
            partial = read_artifact(artifacts, "histories", failed["history_id"])
            validator.validate(partial)
            assert not partial["payload"]["complete"]
            attempt, = partial["payload"]["operations"]
            assert attempt["outcome"] == "unknown" and attempt["result"] is None
            assert await wire.finish() == (b"", b"") and wire.process.returncode == 0

        cli = subprocess.run(
            [executable, "status", state, "lab", json.dumps({"run_id": run_id})],
            capture_output=True, check=True, cwd=cwd, timeout=5,
        )
        assert json.loads(cli.stdout) == status and not cli.stderr
        evidence = {"protocol_version": version, "postgresql": cluster.sql("SHOW server_version;"),
                    "disabled": disabled.events, "enabled": wire.events, "history": history,
                    "trace": trace, "database": rows, "saved_replay": saved,
                    "replay_database": replay_counts, "unknown_history": partial}
        if examine is not None:
            evidence["paradox"] = await examine(cwd, state, version, history, partial)
        return evidence


async def check(output):
    executable = binary()
    cases = []
    for version in (MODERN, LEGACY):
        cases.append(await check_version(executable, version))
        print(f"ACKcident {version}: scoped admission, replay, live evidence and unknown outcome passed")
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({"cases": cases}, indent=2, sort_keys=True) + "\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Save synthetic wire and database evidence")
    asyncio.run(check(parser.parse_args().output))
