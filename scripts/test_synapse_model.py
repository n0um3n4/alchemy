"""Verify the pinned CPU adapter, cancellation, and the Synapse inference profile."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic_ns

from disposable_postgres import disposable_postgres
from test_synapse import (EXECUTABLE, INPUTS, LEGACY, MODERN, PROJECT, SUBMISSION, TOOLS,
                          call, initialize_tools, poll, prepare, read_diagnostics, read_result,
                          start_probe)


ADAPTER = PROJECT / "priv/local_model.py"
MODEL = "2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d"
PROFILE = "inventory_local_count"


def read_event(process, name):
    assert select.select([process.stdout], [], [], 10)[0], (name, "no adapter event")
    event = json.loads(process.stdout.readline())
    assert event["event"] == name, event
    return event


def trial(llama, weights, action):
    mode = ["count", llama, weights, "2"] if action == "completion" else ["stress", llama, weights]
    with subprocess.Popen([sys.executable, "-I", ADAPTER, *mode], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0) as process:
        pidfd = None
        try:
            started = read_event(process, "started")
            pidfd = os.pidfd_open(started["pid"])
            first = read_event(process, "first_token")
            assert first["ttft_us"] > 0
            if action == "cancellation":
                process.stdin.write(b"x")
            elif action == "forced_exit":
                signal.pidfd_send_signal(pidfd, signal.SIGKILL)
            elif action == "adapter_loss":
                start = monotonic_ns()
                process.kill()
                assert process.wait(timeout=5) == -signal.SIGKILL
                assert select.select([pidfd], [], [], 5)[0], "inference survived adapter loss"
                return {"state": "adapter_loss", "reclaimed": True,
                        "exit_us": (monotonic_ns() - start) // 1000, "ttft_us": first["ttft_us"]}

            result = read_event(process, "finished")
            assert process.wait(timeout=5) == 0 and not process.stderr.read()
            assert select.select([pidfd], [], [], 0)[0], "adapter reported before the worker exited"
            assert result["model_sha256"] == MODEL and result["context"] == 256
            assert result["ttft_us"] == first["ttft_us"]
            assert 0 < result["peak_rss_kib"] * 1024 <= result["address_space_bytes"]
            if action == "completion":
                assert result["state"] == "succeeded" and result["value"] == 2, result
            elif action == "cancellation":
                assert result["state"] == "cancelled" and result["returncode"] == -signal.SIGKILL
                assert 0 < result["cancellation_us"] < 2_000_000
            else:
                assert result["state"] == "exited" and result["returncode"] == -signal.SIGKILL
            return {**result, "reclaimed": True}
        finally:
            if pidfd is not None:
                os.close(pidfd)
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


async def wire_cases(cluster, cwd, llama, weights):
    results = []
    for index, revision in enumerate((MODERN, LEGACY)):
        workspace = f"local_{index}"
        command = [EXECUTABLE, "stdio", cluster.socket, workspace, "actor"]
        args = {**SUBMISSION, "profile": PROFILE}
        async with start_probe([*command, *INPUTS], cwd) as disabled:
            meta = await initialize_tools(disabled, revision, TOOLS)
            await call(disabled, meta, 4, "synapse_submit", args, "invalid_input")
            assert await disabled.finish() == (b"", b"")

        launch = [*command, "--local-model", ADAPTER, llama, weights, *INPUTS]
        async with start_probe(launch, cwd) as enabled:
            meta = await initialize_tools(enabled, revision, TOOLS)
            for number, input_id in enumerate(INPUTS, start=1):
                accepted = await call(enabled, meta, 4 + number, "synapse_submit", {
                    **args, "input_id": input_id, "request_key": f"local_{number}",
                })
                run_id = accepted["run_id"]
                final = await poll(enabled, meta, run_id)
                assert final["state"] == "succeeded", final
                value = read_result(EXECUTABLE, cluster, cwd, workspace, run_id)
                expected = 3 - number
                assert value["result"][0] == {"role": "count", "value": expected}, value
                evidence = read_diagnostics(EXECUTABLE, cluster, cwd, workspace, run_id)
                assert any(event.get("step") == 1 and event.get("model_digest") == MODEL
                           for event in evidence["events"])
                results.append({"revision": revision, "input_id": input_id, "typed_count": expected,
                                "durable_dispatches": final["attempt_count"]})
            assert await enabled.finish() == (b"", b"")
    return results


async def main(llama, weights):
    stats = {mode: trial(llama, weights, mode) for mode in (
        "completion", "cancellation", "forced_exit", "adapter_loss",
    )}
    stats["replacement"] = trial(llama, weights, "completion")
    with disposable_postgres() as cluster, TemporaryDirectory(prefix="alchemy-synapse-model-") as tmp:
        prepare(cluster)
        cwd = Path(tmp)
        bad = cwd / "unverified.gguf"
        bad.write_bytes(b"synthetic bad model")
        denied = subprocess.run([EXECUTABLE, "stdio", cluster.socket, "model_denied", "actor",
                                 "--local-model", ADAPTER, llama, bad, *INPUTS],
                                cwd=cwd, capture_output=True, timeout=10)
        assert denied.returncode == 1 and denied.stdout == b""
        assert json.loads(denied.stderr) == {"code": "unavailable_model"}, denied
        cases = await wire_cases(cluster, cwd, llama, weights)
    output = Path("dist/syn-2-local-model.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"processes": stats, "wire": cases}, indent=2) + "\n", encoding="utf8")
    print("Synapse: verified pinned local inference, cancellation, native exit and adapter loss")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("llama", type=Path)
    parser.add_argument("weights", type=Path)
    args = parser.parse_args()
    asyncio.run(main(args.llama.absolute(), args.weights.absolute()))
