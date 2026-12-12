"""Prove explicit effect admission and inspect synthetic destination retry outcomes."""

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from disposable_postgres import disposable_postgres
from test_synapse import (EXECUTABLE, INPUTS, MODERN, PROJECT, SUBMISSION, TOOLS,
                          call, initialize_tools, poll, prepare, start_probe)


def check_timeouts(cluster):
    process = subprocess.run(
        ["mix", "test", "test/effects_test.exs", "--warnings-as-errors"], cwd=PROJECT,
        env={**os.environ, "MIX_ENV": "test", "ALCHEMY_SYN_TEST_SOCKET": str(cluster.socket)},
        timeout=30, text=True, capture_output=True,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    cases = [json.loads(case) for case in re.findall(r"SYN-2\.2 (\{[^\n]+\})", process.stdout)]
    assert len(cases) == 4, process.stdout
    return sorted(cases, key=lambda item: (item["policy"], item["boundary"]))


async def exercise(cluster, cwd):
    base = [EXECUTABLE, "stdio", cluster.socket, "effect_wire", "actor"]
    profile = "inventory_deduplicated"
    async with start_probe([*base, *INPUTS], cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        await call(wire, meta, 4, "synapse_submit", {**SUBMISSION, "profile": profile}, "invalid_input")
        assert await wire.finish() == (b"", b"")

    async with start_probe([*base, "--effects", *INPUTS], cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        results = []
        for index, policy in enumerate(("deduplicated", "unprotected")):
            accepted = await call(wire, meta, 4 + index, "synapse_submit", {
                **SUBMISSION, "profile": f"inventory_{policy}", "request_key": f"enabled_{policy}",
            })
            run = accepted["run_id"]
            result = await poll(wire, meta, run)
            assert result["state"] == "succeeded" and result["attempt_count"] == 4
            delivered = cluster.sql("""
                SELECT d.policy, d.resolved, count(e.delivery_key)
                FROM synapse_dispatches d LEFT JOIN synapse_synthetic_effects e USING (operation_key)
                WHERE d.run_id = :'run' GROUP BY d.policy, d.resolved;
            """, variables=(("run", run),), read_only=True)
            assert delivered == f"{policy}|t|1"
            results.append({"policy": policy, "state": "succeeded", "effects": 1})
        assert await wire.finish() == (b"", b"")
    return results


async def main():
    with disposable_postgres() as cluster:
        prepare(cluster)
        cases = check_timeouts(cluster)
        with TemporaryDirectory(prefix="alchemy-synapse-effects-") as directory:
            admitted = await exercise(cluster, Path(directory))
    path = Path("dist/syn-2-effects.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"timeouts": cases, "wire": admitted}, indent=2) + "\n", encoding="utf8")
    print("Synapse: safe retries preserved one effect and unprotected timeouts required review")


if __name__ == "__main__":
    asyncio.run(main())
