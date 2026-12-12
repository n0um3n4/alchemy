"""Check that corrupt synthetic evidence cannot look like a successful ACKcident run."""

import asyncio
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from disposable_postgres import disposable_postgres
from test_ack_control import ARGS, audit, hold_effect_writes, launch
from test_ackcident import LAB, TOOLS, binary, finished, read_artifact, success
from check_stdio import MODERN, initialize_tools, start_probe


ZERO = {"active_leases": 0, "reconciliation_errors": 0, "unexpected_retries": 0, "cleanup_failures": 0}


def metrics(executable, state, workspace="lab"):
    check = subprocess.run([executable, "metrics", state, workspace], capture_output=True, check=True, timeout=5)
    assert not check.stderr
    return json.loads(check.stdout)


async def omitted_effect(executable, cwd, cluster):
    state = cwd / "omitted"
    cluster.sql("""
        CREATE FUNCTION ackcident_lab.test_omit_effect() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog AS $$
        BEGIN
            DELETE FROM ackcident_lab.effects WHERE run_id = NEW.run_id AND attempt = NEW.attempt;
            RETURN NEW;
        END
        $$;
        CREATE TRIGGER test_omit_effect AFTER INSERT ON ackcident_lab.effects
        FOR EACH ROW EXECUTE FUNCTION ackcident_lab.test_omit_effect();
    """)
    try:
        async with start_probe(launch(executable, state, cluster), cwd) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            async with hold_effect_writes(cluster):
                run = await success(wire, meta, 4, "ackcident_run", {**ARGS, "request_key": "omit_effect"})
                assert metrics(executable, state) == {**ZERO, "active_leases": 1}
            _, status = await asyncio.wait_for(finished(wire, meta, 4, run["run_id"]), 10)
            assert status["state"] == "failed" and status["attempt_count"] == 1, status
            history = read_artifact(state / "artifacts.sqlite", "histories", status["history_id"])
            assert history["payload"]["complete"] is False
            assert history["payload"]["operations"][0]["outcome"] == "unknown"
            assert history["payload"]["operations"][0]["result"] is None
            assert await wire.finish() == (b"", b"")
        independent = audit(cluster)
        assert independent == f"{run['run_id']}|1|0|0"
        counters = metrics(executable, state)
        assert counters == {**ZERO, "reconciliation_errors": 1}
        assert metrics(executable, state, "other") == ZERO
        return {"physical_counts": independent, "history": history, "counters": counters}
    finally:
        cluster.sql("DROP TRIGGER test_omit_effect ON ackcident_lab.effects; DROP FUNCTION ackcident_lab.test_omit_effect();")


def attempt(seq):
    return {"type": "attempt", "attempt": seq, "outcome": "committed", "delta": 1, "crashed": seq == 1}


async def recorder_control(executable, cwd, socket, name, frames, retained, expected):
    worker = cwd / f"{name}_worker"
    journal = "\n".join(json.dumps(frame) for frame in [*frames, {"type": "finished", "acknowledged": True}])
    worker.write_text(f"""#!/usr/bin/env python3
import os
import sys
assert sys.argv[1] == '--lease-stdin' and os.read(0, 1) == b'\\x01'
print({journal!r})
""", encoding="utf8")
    worker.chmod(0o700)
    state = cwd / name
    argv = [executable, "stdio", state, "lab", "--lab", worker, socket]
    async with start_probe(argv, cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        run = await success(wire, meta, 4, "ackcident_run", {
            **ARGS, "scenario": "worker_crash_after_commit", "request_key": name,
        })
        _, status = await asyncio.wait_for(finished(wire, meta, 4, run["run_id"]), 5)
        assert status["state"] == "failed" and status["attempt_count"] == retained, status
        if retained:
            history = read_artifact(state / "artifacts.sqlite", "histories", status["history_id"])
            assert history["payload"]["complete"] is False
        else:
            assert "history_id" not in status
        assert await wire.finish() == (b"", b"")
    counters = metrics(executable, state)
    assert counters == {**ZERO, expected: 1}
    return {"retained_attempts": retained, "failure": name, "counters": counters}


async def main():
    with disposable_postgres() as cluster, TemporaryDirectory(prefix="alchemy-ack-diagnostics-") as tmp:
        cwd = Path(tmp)
        executable = binary()
        cluster.sql((LAB / "priv/lab.sql").read_text(encoding="utf8"))
        report = {"omitted_effect": await omitted_effect(executable, cwd, cluster)}
        cases = [
            ("duplicate", [attempt(1), attempt(1), attempt(2)], 1, "unexpected_retries"),
            ("swapped", [attempt(2), attempt(1)], 0, "unexpected_retries"),
            ("cleanup", [attempt(1), attempt(2), {"type": "cleanup_failed"}], 2, "cleanup_failures"),
        ]
        report["recorder_controls"] = [
            await recorder_control(executable, cwd, cluster.socket, *case) for case in cases
        ]
    path = Path("dist/ack-2-diagnostics.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print("ACKcident: omitted effect, duplicate and swapped attempt records, and failed cleanup detected")


if __name__ == "__main__":
    asyncio.run(main())
