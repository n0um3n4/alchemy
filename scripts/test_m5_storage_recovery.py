"""Verify evidence remains readable when a disposable filesystem fills."""

import argparse
import asyncio
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from disposable_postgres import prepared_postgres, running_postgres
from package_candidates import MANIFEST, PRODUCT_FILES, check_package, checksum, package_manifest
from test_ackcident import ROOT, TOOLS as ACK_TOOLS, counts, finished, records
from test_blackbox import TOOLS as BBX_TOOLS, run as blackbox
from test_entropy import TOOLS as ENT_TOOLS, cli as entropy
from test_m4_compat import commit
from test_paradox import TOOLS as PAR_TOOLS, cli as paradox
from test_synapse import INPUTS, MODERN, SUBMISSION, TOOLS as SYN_TOOLS
from test_synapse import check_tool_failure, initialize_tools, poll, start_probe

SCOPE = "storage_lab"
RECOVERY = {"busy": "backoff", "internal": "none", "unavailable_reference": "resolve_reference"}


def recovery_inputs(folder, packages, report):
    if packages is None:
        report["source_commit"] = report["harness_commit"]
        return {product: {name: ROOT / path for name, path in files.items()}
                for product, files in PRODUCT_FILES.items()}
    manifest = package_manifest(packages)
    report["source_commit"] = manifest["source_commit"]
    report["manifest_sha256"] = checksum(packages / MANIFEST)
    installed = {}
    for product, paths in PRODUCT_FILES.items():
        destination = folder / "installed" / product
        check_package(packages, manifest, product, destination)
        installed[product] = {name: destination / name for name in paths}
    return installed


@contextmanager
def full(mount):
    data = mount / "allocated-by-test"
    try:
        assert mount.is_mount()
        with data.open("xb", buffering=0) as file:
            block = bytes(256 * 1024)
            while True:
                try:
                    if not file.write(block):
                        raise AssertionError("disposable storage made no progress")
                except OSError as failure:
                    assert failure.errno == errno.ENOSPC, failure
                    break
        assert os.statvfs(mount).f_bavail == 0
        yield data.stat().st_size
    finally:
        data.unlink(missing_ok=True)


def snapshots(directory, pattern):
    return {path.name: checksum(path) for path in directory.glob(pattern) if path.is_file()}


async def tool(wire, meta, number, method, arguments, error=None):
    reply = await wire.request(number, "tools/call", {**meta, "name": method, "arguments": arguments})
    if error is not None:
        correlation = await check_tool_failure(wire, reply, error, RECOVERY[error])
        return {"code": error, "correlation_id": correlation}
    assert not reply["result"]["isError"], reply
    return reply["result"]["structuredContent"]


async def ackcident(folder, mount, lab, inputs):
    state = mount / "ackcident"
    worker = inputs["libexec/ackcident_lab"]
    lab.sql(inputs["priv/lab.sql"].read_text(encoding="utf8"))
    command = [inputs["bin/ackcident"], "stdio", state, SCOPE, "--lab", worker, lab.socket]
    async with start_probe(command, folder) as wire:
        meta = await initialize_tools(wire, MODERN, ACK_TOOLS)
        args = {"scenario": "no_fault", "variant": "naive", "seed": 1, "request_key": "prior"}
        first = await tool(wire, meta, 4, "ackcident_run", args)
        number, original = await finished(wire, meta, 4, first["run_id"])
        pending = {**args, "request_key": "storage_recovery"}
        with full(mount) as allocated:
            denied = await tool(wire, meta, number + 1, "ackcident_run", pending, "busy")
            assert records(state / "runs.sqlite", "runs") == 1
        started = monotonic()
        restored = await tool(wire, meta, number + 2, "ackcident_status", {"run_id": first["run_id"]})
        assert restored == original
        accepted = await tool(wire, meta, number + 3, "ackcident_run", pending)
        _, retried = await finished(wire, meta, number + 3, accepted["run_id"])
        assert retried["state"] == "completed"
        assert counts(lab, first["run_id"])["effects"] == counts(lab, accepted["run_id"])["effects"] == 1
        assert records(state / "runs.sqlite", "runs") == 2
        assert await wire.finish() == (b"", b"")
    return {"full_bytes": allocated, "failure": denied, "recovery_ms": round(1000 * (monotonic() - started)),
            "worker_sha256": checksum(worker),
            "saved_history_id": original["history_id"], "new_history_id": retried["history_id"]}


async def paradox_cases(folder, mount, inputs):
    state = mount / "paradox"
    executable = inputs["bin/paradox"]
    paradox(executable, folder, "import", state, SCOPE, inputs["examples/duplication/art_history.json"])
    paradox(executable, folder, "grant", state, SCOPE, "art_history")
    async with start_probe([executable, "stdio", state, SCOPE], folder) as wire:
        meta = await initialize_tools(wire, MODERN, PAR_TOOLS)
        args = {"history_id": "art_history"}
        first = await tool(wire, meta, 4, "paradox_check", args)
        prior = await tool(wire, meta, 5, "paradox_explain", {"verdict_id": first["verdict_id"]})
        with full(mount) as allocated:
            denied = await tool(wire, meta, 6, "paradox_check", args, "busy")
            assert records(state / "artifacts.sqlite", "verdicts") == 1
        started = monotonic()
        assert await tool(wire, meta, 7, "paradox_explain", {"verdict_id": first["verdict_id"]}) == prior
        retry = await tool(wire, meta, 8, "paradox_check", args)
        assert retry["verdict"] == "violated" and retry["reason"] == "duplicate_effect"
        assert records(state / "artifacts.sqlite", "verdicts") == 2
        assert await wire.finish() == (b"", b"")
    return {"full_bytes": allocated, "failure": denied, "recovery_ms": round(1000 * (monotonic() - started)),
            "saved_verdict": first["verdict_id"], "next_verdict": retry["verdict_id"]}


async def blackbox_cases(folder, mount, inputs):
    state = mount / "blackbox"
    state.mkdir(mode=0o700)
    executable = inputs["bin/blackbox"]
    source = inputs["examples/duplication/art_source.json"]
    fixture = json.loads(source.read_bytes())
    blackbox(folder, "import-trace", state, SCOPE, source, executable=executable)
    second = folder / "second-trace.json"
    second.write_text(json.dumps({**fixture, "artifact_id": "storage_trace"}), encoding="utf8")
    blackbox(folder, "import-trace", state, SCOPE, second, executable=executable)
    async with start_probe([executable, "stdio", state, SCOPE], folder) as wire:
        meta = await initialize_tools(wire, MODERN, BBX_TOOLS)
        first = await tool(wire, meta, 4, "blackbox_investigate", {"source_id": "art_source"})
        before = blackbox(folder, "report", state, SCOPE, first["report_id"], executable=executable)
        with full(mount) as allocated:
            denied = await tool(wire, meta, 5, "blackbox_investigate", {"source_id": "storage_trace"}, "internal")
            assert records(state / "blackbox.sqlite", "records") == 3
        started = monotonic()
        assert blackbox(folder, "report", state, SCOPE, first["report_id"], executable=executable) == before
        retry = await tool(wire, meta, 6, "blackbox_investigate", {"source_id": "storage_trace"})
        assert retry["finding_count"] == 1 and records(state / "blackbox.sqlite", "records") == 4
        assert await wire.finish() == (b"", b"")
    return {"full_bytes": allocated, "failure": denied, "recovery_ms": round(1000 * (monotonic() - started)),
            "saved_report": first["report_id"], "next_report": retry["report_id"]}


async def entropy_cases(folder, mount, inputs):
    state = mount / "entropy"
    executable = inputs["bin/entropy"]
    for name, value in (("base", 1), ("head", 2)):
        folder_input = folder / name / "src"
        folder_input.mkdir(parents=True)
        (folder_input / "store.rs").write_text(f"pub fn read() -> u32 {{ {value} }}", encoding="utf8")
        entropy(executable, folder, "snapshot", state, SCOPE, name, folder_input.parent)
    entropy(executable, folder, "diff", state, SCOPE, "change", "base", "head")
    registered = state / SCOPE
    async with start_probe([executable, "stdio", state, SCOPE], folder) as wire:
        meta = await initialize_tools(wire, MODERN, ENT_TOOLS)
        args = {"diff_id": "change"}
        first = await tool(wire, meta, 4, "entropy_impact", args)
        previous = snapshots(registered, "report_*.data")
        with full(mount) as allocated:
            denied = await tool(wire, meta, 5, "entropy_impact", args, "internal")
            assert snapshots(registered, "report_*.data") == previous
        started = monotonic()
        assert snapshots(registered, "report_*.data") == previous
        saved = registered / "snapshot_base.data"
        original = saved.read_bytes()
        saved.write_bytes(original[:-1] + b" ")
        corrupt = await tool(wire, meta, 6, "entropy_index", {"snapshot_id": "base"}, "unavailable_reference")
        saved.write_bytes(original)
        retry = await tool(wire, meta, 7, "entropy_impact", args)
        assert retry["coverage"] == "complete" and len(snapshots(registered, "report_*.data")) == 2
        assert await wire.finish() == (b"", b"")
    return {"full_bytes": allocated, "failure": denied, "corrupt_snapshot": corrupt,
            "recovery_ms": round(1000 * (monotonic() - started)), "saved_report": first["report_id"],
            "next_report": retry["report_id"]}


async def synapse_cases(folder, mount, lab, inputs):
    lab.sql(inputs["priv/submissions.sql"].read_text(encoding="utf8"))
    lab.sql("""
        CREATE TABLE storage_recovery_probe (entry integer);
        GRANT INSERT ON storage_recovery_probe TO synapse_worker;
        CREATE FUNCTION test_storage_admission() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          INSERT INTO storage_recovery_probe VALUES (1);
          RETURN NEW;
        END;
        $$;
        """)
    command = [inputs["bin/synapse"], "stdio", lab.socket, SCOPE, "actor", *INPUTS]
    async with start_probe(command, folder) as wire:
        meta = await initialize_tools(wire, MODERN, SYN_TOOLS)
        original = await tool(wire, meta, 4, "synapse_submit", {**SUBMISSION, "request_key": "prior"})
        prior = await poll(wire, meta, original["run_id"])
        assert prior["state"] == "succeeded"
        lab.sql("""
            CREATE TRIGGER synthetic_storage_growth BEFORE INSERT ON synapse_runs
            FOR EACH ROW EXECUTE FUNCTION test_storage_admission();
            """)
        with full(mount) as allocated:
            denied = await tool(wire, meta, 120, "synapse_submit",
                                {**SUBMISSION, "request_key": "storage_recovery"}, "busy")
            assert lab.sql("SELECT count(*) FROM synapse_runs;", read_only=True) == "1"
        started = monotonic()
        lab.sql("DROP TRIGGER synthetic_storage_growth ON synapse_runs;")
        saved = await tool(wire, meta, 121, "synapse_status", {"run_id": original["run_id"]})
        assert saved["artifact_id"] == prior["artifact_id"]
        admitted = await tool(wire, meta, 122, "synapse_submit", {**SUBMISSION, "request_key": "storage_recovery"})
        completed = await poll(wire, meta, admitted["run_id"])
        assert completed["state"] == "succeeded"
        assert lab.sql("SELECT count(*) FROM synapse_runs;", read_only=True) == "2"
        assert await wire.finish() == (b"", b"")
    return {"full_bytes": allocated, "failure": denied, "recovery_ms": round(1000 * (monotonic() - started)),
            "saved_artifact": saved["artifact_id"], "next_artifact": completed["artifact_id"]}


def inside(folder, host_net, host_mount, uid, gid, packages=None):
    for name, previous in (("net", host_net), ("mnt", host_mount)):
        assert Path(f"/proc/self/ns/{name}").stat().st_ino != int(previous)
    small, database = folder / "storage", folder / "database"
    limits_mib = {"storage": 2, "database": 96}
    for mount in (small, database):
        mount.mkdir(mode=0o700)
        if os.getuid() == 0:
            os.chown(mount, int(uid), int(gid))
        options = f"size={limits_mib[mount.name]}m,uid={uid},gid={gid},mode=0700,nodev,nosuid,noexec"
        subprocess.run(["mount", "-t", "tmpfs", "-o", options, "tmpfs", mount], check=True, timeout=5)
    if os.getuid() == 0:
        assert int(uid) > 0 and int(gid) > 0
        os.setgroups([])
        os.setgid(int(gid))
        os.setuid(int(uid))
    assert os.getuid() == int(uid) and os.getuid() != 0
    report = {"harness_commit": commit(ROOT), "volume_limits_mib": limits_mib, "passed": False, "products": {}}
    products = report["products"]
    inputs = {}
    try:
        inputs = recovery_inputs(folder, Path(packages) if packages else None, report)
        with prepared_postgres() as (lab, data, log), running_postgres(lab, data, log):
            products["ackcident"] = asyncio.run(ackcident(folder, small, lab, inputs["ackcident"]))
        products["paradox"] = asyncio.run(paradox_cases(folder, small, inputs["paradox"]))
        products["blackbox"] = asyncio.run(blackbox_cases(folder, small, inputs["blackbox"]))
        products["entropy"] = asyncio.run(entropy_cases(folder, small, inputs["entropy"]))
        with prepared_postgres(data_parent=database) as (lab, data, log), running_postgres(lab, data, log):
            products["synapse"] = asyncio.run(synapse_cases(folder, database, lab, inputs["synapse"]))
        report["passed"] = True
    finally:
        for product, result in products.items():
            result["build_sha256"] = checksum(inputs[product][f"bin/{product}"])
        (folder / "storage-recovery.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


def main(output, namespace, packages=None):
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="alchemy-storage-recovery-") as tmp:
        folder = Path(tmp)
        outer = [str(Path(f"/proc/self/ns/{name}").stat().st_ino) for name in ("net", "mnt")]
        command = [*shlex.split(namespace), sys.executable, __file__, "--inside", folder, *outer,
                   str(os.getuid()), str(os.getgid())]
        if packages is not None:
            command.append(packages.resolve())
        result = subprocess.run(command, timeout=220)
        report = folder / "storage-recovery.json"
        if report.exists():
            output.write_bytes(report.read_bytes())
        assert result.returncode == 0 and report.exists()
    print("All five servers preserved and recovered owned evidence after the full-volume condition")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inside"]:
        inside(Path(sys.argv[2]), *sys.argv[3:])
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--output", type=Path, default=Path("dist/m5-storage-recovery.json"))
        parser.add_argument("--namespace", required=True)
        parser.add_argument("--packages", type=Path, help="directory of the verified candidate archives")
        args = parser.parse_args()
        main(args.output, args.namespace, args.packages)
