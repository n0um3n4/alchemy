"""Run the synthetic reservation change through five independent MCP processes."""

import argparse
import asyncio
from contextlib import closing
from copy import deepcopy
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import secrets
import shlex
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from disposable_postgres import Cluster, disposable_postgres
from disposable_rabbitmq import disposable_rabbitmq, verify_namespace
from test_ack_control import until
from test_ack_lab import counts
from test_ackcident import (LAB, LEGACY, MODERN, REQUEST, ROOT, TOOLS as ACK_TOOLS, denied,
                             finished, initialize_tools, read_artifact, start_probe, success)
from test_blackbox import (EXECUTABLE as BBX, TOOLS as BBX_TOOLS, call as bbx_call, run as bbx_cli)
from test_entropy import TOOLS as ENT_TOOLS, call as ent_call, cli as ent_cli
from test_paradox import TOOLS as PAR_TOOLS, check_and_explain, cli as par_cli, records
from test_synapse import TOOLS as SYN_TOOLS, call as syn_call, poll, prepare
from test_synapse_blackbox import command as syn_command, grant, read as syn_read


ACK, PAR, ENT = (ROOT / "target/release" / name for name in ("ackcident", "paradox", "entropy"))
SYN = ROOT / "elixir/synapse/synapse"
WORKER = LAB / "ackcident_lab"
SCENARIO = "worker_crash_after_commit"


def write(path, value):
    data = (json.dumps(value, indent=2) + "\n").encode()
    path.write_bytes(data)
    return sha256(data).hexdigest()


def clean(path):
    path.mkdir(mode=0o700)
    return path


def run(*args, cwd, error=None):
    process = subprocess.run(args, cwd=cwd, capture_output=True, timeout=40)
    if error is not None:
        assert process.returncode == 1 and not process.stdout, process
        assert json.loads(process.stderr)["code"] == error
        return
    assert process.returncode == 0 and not process.stderr, process
    return json.loads(process.stdout)


async def impact(cwd, workspace, version):
    state = clean(cwd / "entropy")
    for variant, count in (("base", 1), ("head", 2)):
        tree = clean(cwd / variant)
        (tree / "store.ex").write_text(
            f"defmodule Inventory.Store do\n  def reserve, do: {count}\nend\n", encoding="utf8")
        (tree / "worker.ex").write_text(
            "defmodule Inventory.Worker do\n  def run(callback) do\n"
            "    Inventory.Store.reserve()\n    callback.reserve()\n  end\nend\n", encoding="utf8")
        ent_cli(ENT, cwd, "snapshot", state, workspace, variant, tree)
    ent_cli(ENT, cwd, "diff", state, workspace, "change", "base", "head", "inventory_scenarios_v1")
    ent_cli(ENT, cwd, "diff", state, workspace, "no_mapping", "base", "head")
    async with start_probe([ENT, "stdio", state, workspace], cwd) as wire:
        meta = await initialize_tools(wire, version, ENT_TOOLS)
        report = await ent_call(wire, meta, 4, "entropy_impact", {"diff_id": "change"})
        assert report["coverage"] == "partial" and report["suggested_scenarios"] == [SCENARIO]
        witness = await ent_call(wire, meta, 5, "entropy_explain", {
            "report_id": report["report_id"], "module": "Inventory.Worker",
        })
        edge, = witness["path"]
        assert (edge["from"], edge["to"]) == ("Inventory.Worker", "Inventory.Store")
        omitted = await ent_call(wire, meta, 6, "entropy_impact", {"diff_id": "no_mapping"})
        assert omitted["suggested_scenarios"] == []
        assert await wire.finish() == (b"", b"")
    envelope = ent_cli(ENT, cwd, "report", state, workspace, report["report_id"])
    assert envelope["payload"]["changed"] == ["Inventory.Store"]
    assert envelope["payload"]["affected"] == ["Inventory.Worker"]
    return {"report": envelope, "witness": witness, "unmapped": omitted, "wire": wire.events}


async def ack_trials(cwd, cluster, workspace, version, seed, port, controls):
    state = clean(cwd / "ackcident")
    launch = [ACK, "stdio", state, workspace, "--lab", WORKER, cluster.socket]
    backend = "rabbitmq" if port else "otp"
    if port:
        launch.extend(["--rabbitmq", str(port)])
    async with start_probe(launch, cwd) as wire:
        meta = await initialize_tools(wire, version, ACK_TOOLS)
        arguments = {**REQUEST, "scenario": SCENARIO, "backend": backend,
                     "seed": seed, "request_key": "approved"}
        started = await success(wire, meta, 4, "ackcident_run", arguments)
        number, original = await asyncio.wait_for(finished(wire, meta, 4, started["run_id"]), 20)
        repeated = await success(wire, meta, number + 1, "ackcident_run", arguments)
        assert repeated["run_id"] == started["run_id"]
        await denied(wire, meta, number + 2, {**arguments, "variant": "idempotent"},
                     "conflict", "reconcile")
        replay = await success(wire, meta, number + 3, "ackcident_replay", {
            "run_id": started["run_id"], "variant": "idempotent", "request_key": "replay",
        })
        number, fixed = await asyncio.wait_for(finished(wire, meta, number + 3, replay["run_id"]), 20)
        export = await success(wire, meta, number + 1, "ackcident_export_regression", {
            "run_id": original["run_id"],
        }) if controls else None
        assert await wire.finish() == (b"", b"")

    traces = {}
    for label, status, effects, effect_counts in (
        ("naive", original, 2, [1, 1]), ("idempotent", fixed, 1, [1, 0]),
    ):
        assert status["state"] == "completed" and status["attempt_count"] == 2
        observed = counts(cluster, status["run_id"])
        assert observed == {"deliveries": 1, "attempts": 2, "effects": effects, "acknowledgements": 1}
        store = state / "artifacts.sqlite"
        history = read_artifact(store, "histories", status["history_id"], workspace)
        trace = read_artifact(store, "failure_traces", status["trace_id"], workspace)
        assert history["run_id"] == trace["run_id"] == status["run_id"]
        assert [entry["result"] for entry in history["payload"]["operations"]] == effect_counts
        assert trace["payload"]["events"][1]["event"] == "worker_crashed"
        traces[label] = {"history": history, "trace": trace, "status": status, "database": observed}

    checks = {}
    if export:
        assert (export["backend"], export["scenario"], export["seed"]) == (backend, SCENARIO, seed)
        fixture = cwd / "regression.json"
        write(fixture, export)
        verification = [ACK, "verify-regression", cwd / "regression_state", workspace,
                        "--lab", WORKER, cluster.socket]
        if port:
            verification.extend(["--rabbitmq", str(port)])
        replayed = run(*verification, fixture, cwd=cwd)
        assert counts(cluster, replayed["run_id"])["effects"] == replayed["effects"] == 1
        edited = dict(export, fixture_sha256="0" * 64)
        write(fixture, edited)
        run(*verification, fixture, cwd=cwd, error="unsupported_schema")
        assert records(cwd / "regression_state/runs.sqlite", "runs") == 1
        checks.update(regression=export, verified_regression=replayed, corrupt_manifest="unsupported_schema")
    return traces, wire.events, checks


async def check_history(cwd, workspace, version, traces, controls):
    state = clean(cwd / "paradox")
    expected = {
        "naive": ["violated", "duplicate_effect", ["op_1", "op_2"]],
        "idempotent": ["satisfied", "no_duplicate", []],
    }
    histories = {label: value["history"] for label, value in traces.items()}
    if controls:
        partial = deepcopy(histories["naive"])
        partial["artifact_id"] = "missing_observation"
        partial["payload"]["operations"] = partial["payload"]["operations"][:1]
        partial["payload"]["complete"] = False
        histories["partial"] = partial
        expected["partial"] = ["inconclusive", "incomplete_history", []]
        incompatible = dict(partial, artifact_id="future_history", schema_version=2)
        path = cwd / "future.json"
        write(path, incompatible)
        par_cli(PAR, cwd, "import", state, workspace, path, error="unsupported_schema")

    for label, history in histories.items():
        path = cwd / f"{label}_history.json"
        write(path, history)
        par_cli(PAR, cwd, "import", state, workspace, path)
        par_cli(PAR, cwd, "grant", state, workspace, history["artifact_id"])
    async with start_probe([PAR, "stdio", state, workspace], cwd) as wire:
        meta = await initialize_tools(wire, version, PAR_TOOLS)
        verdicts = {label: await check_and_explain(wire, meta, 4 + index * 2, history, expected[label])
                    for index, (label, history) in enumerate(histories.items())}
        assert await wire.finish() == (b"", b"")
    return {"verdicts": verdicts, "wire": wire.events, "future_schema_denied": controls}


async def investigate(cwd, cluster, workspace, version, traces, controls):
    state = clean(cwd / "blackbox")
    paths = {label: cwd / f"{label}_trace.json" for label in traces}
    for label, path in paths.items():
        write(path, traces[label]["trace"])
        bbx_cli(cwd, "import-trace", state, workspace, path)

    inputs = [value["trace"]["artifact_id"] for value in traces.values()]
    grants = cwd / "blackbox_grant.json"
    grant(grants, workspace, inputs)
    direct_results = {}
    async with start_probe([BBX, "stdio", state, workspace], cwd) as box:
        bbx_meta = await initialize_tools(box, version, BBX_TOOLS)
        for number, (label, evidence) in enumerate(traces.items()):
            source = evidence["trace"]["artifact_id"]
            direct = await bbx_call(box, bbx_meta, 4 + number, "blackbox_investigate", {"source_id": source})
            count = 1 if label == "naive" else 0
            assert direct["finding_count"] == count and direct["gap_count"] == 0
            envelope = bbx_cli(cwd, "report", state, workspace, direct["report_id"])
            findings = envelope["payload"]["findings"]
            assert len(findings) == count
            if findings:
                assert findings[0]["evidence"] == [{"source_id": source, "seq": 1}, {"source_id": source, "seq": 4}]
                for index, sequence in enumerate((1, 4)):
                    observed = await bbx_call(box, bbx_meta, 70 + index, "blackbox_evidence", {
                        "report_id": direct["report_id"], "source_id": source, "seq": sequence,
                    })
                    assert observed["event"] == "committed" and observed["attempt"] == index + 1
            direct_results[label] = {"source": source, "summary": direct, "report": envelope}

        async with start_probe(syn_command(BBX, "stdio", cluster, workspace, state, grants, inputs), cwd) as syn:
            syn_meta = await initialize_tools(syn, version, SYN_TOOLS)
            for number, (label, direct) in enumerate(direct_results.items()):
                accepted = await syn_call(syn, syn_meta, 4 + number, "synapse_submit", {
                    "input_id": direct["source"], "profile": "investigate_failure", "request_key": label,
                })
                final = await poll(syn, syn_meta, accepted["run_id"])
                assert final["state"] == "succeeded" and final["attempt_count"] == 1, final
                result = syn_read("result", cluster, workspace, state, grants, accepted["run_id"], inputs)
                assert result["result"] == direct["summary"]
                assert result["artifact"]["input_ids"] == [direct["source"], direct["summary"]["report_id"]]
                direct["agent_run"] = result["artifact"]
            if controls:
                grant(grants, workspace, inputs, enabled=False)
                await syn_call(syn, syn_meta, 80, "synapse_submit", {
                    "input_id": inputs[0], "profile": "investigate_failure", "request_key": "revoked",
                }, "unavailable_reference")
                actual = cluster.sql("""
                    SELECT count(*) FROM synapse_runs WHERE workspace_id = :'scope';
                    """, variables=(("scope", workspace),), read_only=True)
                assert actual == "2"
            assert await syn.finish() == (b"", b"")

        if controls:
            with closing(sqlite3.connect(state / "blackbox.sqlite")) as writer, writer:
                writer.execute("UPDATE records SET expires = 1 WHERE id = ?", (inputs[1],))
            await bbx_call(box, bbx_meta, 90, "blackbox_investigate", {"source_id": inputs[1]},
                           "unavailable_reference")
        assert await box.finish() == (b"", b"")
    assert records(state / "blackbox.sqlite", "records") == 4
    return {"observations": direct_results, "blackbox_wire": box.events, "synapse_wire": syn.events,
            "revoked_admission_denied": controls, "expired_reference_denied": controls}


async def pair(parent, cluster, index, seed, *, broker=None):
    backend = "rabbitmq" if broker else "otp"
    workspace = f"{backend}_{index}"
    version = MODERN if index % 2 == 0 else LEGACY
    cwd = clean(parent / workspace)
    mapping = await impact(cwd, workspace, version)
    traces, ack_wire, controls = await ack_trials(cwd, cluster, workspace, version, seed,
                                                broker.port if broker else None, index == 0)
    verdicts = await check_history(cwd, workspace, version, traces, index == 0)
    reports = await investigate(cwd, cluster, workspace, version, traces, index == 0)
    if broker:
        await until(lambda: not broker.queues())
    return {"protocol": version, "backend": backend, "seed": seed, "scope": workspace,
            "entropy": mapping, "ackcident": traces, "ack_wire": ack_wire,
            "paradox": verdicts, "investigations": reports, "controls": controls}


def namespace_case(rabbitmq, socket, directory, original, trials, uid, gid):
    verify_namespace(int(original))
    mapping = Path("/proc/self/uid_map").read_text().split()
    if os.getuid() == 0 and mapping[:2] == ["0", "0"]:
        assert int(uid) > 0 and int(gid) > 0
        os.setgroups([])
        os.setgid(int(gid))
        os.setuid(int(uid))
    cluster = Cluster(Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip()), Path(socket))

    async def execute(broker, work):
        for index in range(int(trials)):
            entry = await pair(work, cluster, index, 7 + index, broker=broker)
            print(json.dumps(entry, separators=(",", ":")), flush=True)

    with disposable_rabbitmq(Path(rabbitmq), int(original)) as broker:
        asyncio.run(execute(broker, Path(directory)))


def manifest():
    def digest(path):
        with path.open("rb") as file:
            return file_digest(file, "sha256").hexdigest()

    paths = {"ackcident": ACK, "paradox": PAR, "blackbox": BBX, "entropy": ENT, "synapse": SYN,
             "ack_worker": WORKER}
    return {
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "binaries": {name: digest(path) for name, path in paths.items()},
        "contracts": {name: digest(ROOT / f"contracts/v1/{name}") for name in
                      ("duplication.schema.json", "tool-inputs.json", "tool-results.json")},
        "acceptance_script": digest(Path(__file__)),
    }


def preserve_failure(output, record, cause):
    failure = output / f"m4-failed-{secrets.token_hex(8)}.json"
    record["failure"] = cause
    write(failure, record)
    raise AssertionError(f"Integration evidence stopped at {failure}. {cause}")


def exercise(args):
    output = Path("dist")
    output.mkdir(exist_ok=True)
    record = {"build": manifest(), "trial_pairs": args.trials, "trials": []}
    with disposable_postgres() as cluster, TemporaryDirectory(prefix="alchemy-m4-suite-") as directory:
        work = Path(directory)
        cluster.sql((LAB / "priv/lab.sql").read_text(encoding="utf8"))
        prepare(cluster)
        outer = Path("/proc/self/ns/net").stat().st_ino
        command = [*shlex.split(args.namespace), sys.executable, __file__, "--inner",
                   str(args.rabbitmq_root.resolve()), str(cluster.socket), str(work), str(outer),
                   str(args.trials), str(os.getuid()), str(os.getgid())]
        try:
            process = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=420)
        except subprocess.TimeoutExpired as timeout:
            lines = (timeout.stdout or b"").split(b"\n")[:-1]
            record["trials"] = [json.loads(line) for line in lines if line.startswith(b"{")]
            preserve_failure(output, record, "The isolated RabbitMQ run exceeded its deadline.")
        record["trials"] = [json.loads(line) for line in process.stdout.splitlines() if line.startswith(b"{")]
        if process.returncode or process.stderr or len(record["trials"]) != args.trials:
            record["returncode"] = process.returncode
            preserve_failure(output, record, process.stderr.decode(errors="replace")[-8192:])
        record["otp_control"] = asyncio.run(pair(work, cluster, 0, 7))
        complete = cluster.sql("SELECT count(*) FROM synapse_runs WHERE state <> 'succeeded';", read_only=True)
        assert complete == "0"
        record["postgresql"] = cluster.sql("SHOW server_version;", read_only=True)
    output_file = output / ("m4-acceptance.json" if args.trials == 30 else "m4-smoke.json")
    fixture = record["trials"][0]["controls"]["regression"]
    regression = "m4-regression.json" if args.trials == 30 else "m4-smoke-regression.json"
    record["regression_sha256"] = write(output / regression, fixture)
    write(output_file, record)
    print(f"M4: {args.trials} clean RabbitMQ pairs and an OTP pair matched all five processes")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inner"]:
        namespace_case(*sys.argv[2:])
        raise SystemExit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rabbitmq-root", type=Path, required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--approved-scenario", choices=[SCENARIO], required=True)
    parser.add_argument("--trials", type=int, choices=range(1, 31), default=30)
    exercise(parser.parse_args())
