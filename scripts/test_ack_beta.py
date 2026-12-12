"""Verify the OTP and RabbitMQ crash matrix using independent PostgreSQL counts."""

import argparse
import asyncio
from collections import defaultdict
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

from disposable_postgres import Cluster, disposable_postgres
from disposable_rabbitmq import disposable_rabbitmq, verify_namespace
from test_ackcident import REQUEST, TOOLS, binary, finished, success
from test_ack_control import lose_live_worker, until
from test_ack_reduction import reduce_on_backend
from check_stdio import MODERN, initialize_tools, start_probe


ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "elixir/ackcident"
BOUNDARIES = {
    "no_fault": {"naive": [1], "idempotent": [1]},
    "worker_crash_before_commit": {"naive": [0, 1], "idempotent": [0, 1]},
    "worker_crash_after_commit": {"naive": [1, 1], "idempotent": [1, 0]},
    "worker_crash_after_ack": {"naive": [1], "idempotent": [1]},
}


def matrix_in_namespace(args):
    distribution, executable, pg_socket, outer, trials, uid, gid = args

    # The portable CI invocation uses a privileged unshare to configure loopback,
    # then switches back to the runner before opening either isolated service.
    verify_namespace(int(outer))
    mapping = Path("/proc/self/uid_map").read_text().split()
    if os.getuid() == 0 and mapping[:2] == ["0", "0"]:
        assert int(uid) > 0 and int(gid) > 0
        os.setgroups([])
        os.setgid(int(gid))
        os.setuid(int(uid))

    with disposable_rabbitmq(Path(distribution), int(outer)) as broker:
        beam_env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C.UTF-8",
                    "ERL_FLAGS": "+S 2:2 +SDcpu 1 +SDio 1 +A 2"}
        code_paths = [
            option for directory in sorted((PROJECT / "_build/test/lib").glob("*/ebin"))
            for option in ("-pa", str(directory))
        ]
        result = subprocess.run(
            ["elixir", *code_paths, "test/beta_matrix.exs", pg_socket, str(broker.port), trials],
            cwd=PROJECT,
            env=beam_env,
            timeout=180, capture_output=True, text=True,
        )
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        result.check_returncode()
        wire = asyncio.run(replay_on_rabbitmq(Path(executable), pg_socket, broker.port))
        loss = asyncio.run(check_broker_cleanup(Path(executable), pg_socket, broker, code_paths, beam_env))
        postgres_bin = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
        cluster = Cluster(postgres_bin, Path(pg_socket))
        with TemporaryDirectory(prefix="alchemy-ack-broker-reduce-") as directory:
            reduction = asyncio.run(reduce_on_backend(Path(executable), cluster, Path(directory), broker.port))
        print(json.dumps({"frames": result.stdout, "wire": wire, "loss": loss, "reduction": reduction}))


async def check_broker_cleanup(executable, socket, broker, code_paths, beam_env):
    postgres_bin = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    cluster = Cluster(postgres_bin, Path(socket))
    with TemporaryDirectory(prefix="alchemy-ack-loss-") as name:
        async with start_probe(
            ["elixir", *code_paths, PROJECT / "test/beta_matrix.exs", "hold", str(broker.port)],
            PROJECT, env=beam_env,
        ) as holder:
            foreign = (await asyncio.wait_for(holder.process.stdout.readline(), 7)).decode().strip()
            if not foreign:
                exit_code = await asyncio.wait_for(holder.process.wait(), 3)
                diagnostics = await holder.process.stderr.read(1024)
                raise AssertionError(f"The unrelated queue holder exited with {exit_code}: {diagnostics!r}")
            assert foreign.startswith("amq.gen-"), foreign
            await until(lambda: broker.queues() == {foreign})
            loss = await lose_live_worker(
                executable, Path(name), cluster, broker.port,
                visible=lambda: len(broker.queues()) == 2,
            )
            await until(lambda: broker.queues() == {foreign})
            loss.update({"expired_queues": 0, "unrelated_queues": 1})
            assert await holder.finish() == (b"", b"") and holder.process.returncode == 0
        return loss


async def replay_on_rabbitmq(executable, socket, port):
    with TemporaryDirectory(prefix="alchemy-ack-replay-") as name:
        work = Path(name)
        command = [
            executable, "stdio", work / "state", "lab", "--lab",
            PROJECT / "ackcident_lab", socket, "--rabbitmq", str(port),
        ]
        async with start_probe(command, work) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            original = await success(wire, meta, 4, "ackcident_run", {
                **REQUEST, "scenario": "worker_crash_before_and_after_commit", "backend": "rabbitmq",
            })
            last, original_status = await asyncio.wait_for(finished(wire, meta, 4, original["run_id"]), 30)
            assert original_status["state"] == "completed"
            replay = await success(wire, meta, last + 1, "ackcident_replay", {
                "run_id": original["run_id"], "variant": "idempotent", "request_key": "beta_replay",
            })
            assert replay["run_id"] != original["run_id"]
            _, replay_status = await asyncio.wait_for(finished(wire, meta, last + 1, replay["run_id"]), 30)
            assert replay_status["state"] == "completed"
            assert await wire.finish() == (b"", b"") and wire.process.returncode == 0
        return {"original": original_status, "replay": replay_status, "transcript": wire.events}


def verify_frames(encoded, rows, trials):
    frames = defaultdict(list)
    for line in encoded.splitlines():
        value = json.loads(line)
        frames[value.pop("run_id")].append(value)
    assert set(frames) == set(rows)
    cases = []
    seen = set()
    for run_id, records in sorted(frames.items()):
        attempts = records[:-1]
        finish = records[-1]
        assert finish["type"] == "finished" and finish["acknowledged"] is True
        backend = finish["backend"]
        scenario = finish["scenario"]
        variant = finish["variant"]
        trial = finish["trial"]
        key = (backend, scenario, variant, trial)
        assert key not in seen
        seen.add(key)
        expected = BOUNDARIES[scenario][variant]
        assert rows[run_id] == (len(expected), 1, sum(expected)), (key, rows[run_id])
        assert len(attempts) == len(expected), (key, attempts)
        for index, item in enumerate(attempts, 1):
            scheduled_crash = scenario != "no_fault" and index == 1
            rolled_back = scenario == "worker_crash_before_commit" and index == 1
            assert item == {
                "type": "attempt", "attempt": index,
                "outcome": "aborted" if rolled_back else "committed",
                "delta": expected[index - 1], "crashed": scheduled_crash,
            }, (key, item, records)
        cases.append({"run_id": run_id, "frames": records, "observed_effects": rows[run_id][2]})
    assert seen == {
        (backend, scenario, variant, trial)
        for backend in ("otp", "rabbitmq")
        for scenario in BOUNDARIES
        for variant in ("naive", "idempotent")
        for trial in range(1, trials + 1)
    }
    return cases


def exercise(distribution, trials, namespace):
    outer = Path("/proc/self/ns/net").stat().st_ino
    with disposable_postgres() as db:
        assert db.sql("SHOW listen_addresses;", read_only=True) == ""
        db.sql((PROJECT / "priv/lab.sql").read_text(encoding="utf8"))
        run = subprocess.run(
            [*namespace, sys.executable, __file__, "--inner", str(distribution), str(binary()), str(db.socket),
             str(outer), str(trials), str(os.getuid()), str(os.getgid())],
            cwd=ROOT, capture_output=True, text=True, timeout=240,
        )
        if run.stderr:
            print(run.stderr, end="", file=sys.stderr)
        run.check_returncode()
        assert not run.stderr, run.stderr
        values = db.sql("""
            SELECT d.run_id, d.attempts, d.acknowledged::integer, count(e.attempt)
            FROM ackcident_lab.deliveries d LEFT JOIN ackcident_lab.effects e USING (run_id)
            GROUP BY d.run_id ORDER BY d.run_id;
            """, role="ackcident_observer", read_only=True)
        rows = {record[0]: tuple(map(int, record[1:])) for record in
                (line.split("|") for line in values.splitlines())}
        recorded = json.loads(run.stdout)
        wire = recorded["wire"]
        for case, effects in (("original", 2), ("replay", 1)):
            actual = rows.pop(wire[case]["run_id"])
            assert actual == (3, 1, effects)
            wire[case]["database"] = {"attempts": actual[0], "acknowledgements": actual[1], "effects": actual[2]}
        loss = recorded["loss"]
        assert rows.pop(loss["run_id"]) == (1, 0, 0)
        for run_id, trial in recorded["reduction"]["database"].items():
            assert rows.pop(run_id) == (trial["attempts"], trial["acknowledgements"], trial["effects"])
        cases = verify_frames(recorded["frames"], rows, trials)
        return {"postgresql": db.sql("SHOW server_version;", read_only=True), "trials": trials,
                "cases": cases, "replay": wire, "ownership": loss, "reduction": recorded["reduction"]}


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inner"]:
        matrix_in_namespace(sys.argv[2:])
        raise SystemExit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rabbitmq-root", required=True, type=Path)
    parser.add_argument("--trials", type=int, choices=range(1, 26), default=25)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--namespace", default="unshare --user --map-root-user --net --pid --fork --mount-proc")
    args = parser.parse_args()
    report = exercise(args.rabbitmq_root.resolve(), args.trials, shlex.split(args.namespace))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(f"ACK-2: {len(report['cases'])} OTP and RabbitMQ cases matched the independent ledger")
