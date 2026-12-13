"""Start a private four-guest Synapse benchmark from staged runtime files."""

import argparse
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from stage import stage_init, stage_runtime

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / "scripts"))

from disposable_postgres import Cluster
from disposable_rabbitmq import verify_namespace
from package_candidates import MANIFEST, check_package, checksum, verify
from qualification_runner import runner_configuration
from test_m4_compat import commit
from test_synapse import MODERN, TOOLS, initialize_tools, start_probe
import test_synapse_capacity as capacity


KERNEL = Path("/boot/vmlinuz-" + os.uname().release)
REFERENCE = capacity.Workload(warmup=120, seconds=1_800, loss_at=600, restart_after=60)
REHEARSAL = capacity.Workload(warmup=2, seconds=40, loss_at=8, restart_after=5)
DISK_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True)
class Lab:
    output: Path
    staging: Path
    certificates: Path
    workload: capacity.Workload


def provision_identity(directory):
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-days", "1", "-subj", "/CN=Alchemy temporary benchmark",
                    "-keyout", directory / "ca.key", "-out", directory / "ca.crt"],
                   check=True, capture_output=True, timeout=15)
    for slot, name in enumerate(("database", "worker", "observer"), 1):
        instance = directory / name
        instance.mkdir(mode=0o700)
        key, req, cert = (instance / file for file in ("peer.key", "peer.csr", "peer.crt"))
        subprocess.run(["openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                        "-nodes", "-subj", f"/CN=alchemy-{name}", "-keyout", key, "-out", req],
                       check=True, capture_output=True, timeout=15)
        subprocess.run(["openssl", "x509", "-req", "-in", req, "-CA", directory / "ca.crt",
                        "-CAkey", directory / "ca.key", "-set_serial", str(slot), "-days", "1", "-out", cert],
                       check=True, capture_output=True, timeout=15)
        (instance / "ca.crt").write_bytes((directory / "ca.crt").read_bytes())
        req.unlink()


def vm_arguments(lab, node, cpus, role, log, disk):
    identity = lab.certificates / role
    delay = max(2, lab.workload.warmup // 2)
    args = [
        "taskset", "--cpu-list", ",".join(map(str, cpus)), "qemu-system-x86_64",
        "-machine", "q35,accel=kvm", "-cpu", "host", "-smp", str(len(cpus)),
        "-m", "8192" if disk else "4096", "-display", "none", "-monitor", "none", "-no-reboot",
        "-serial", f"file:{log}", "-kernel", KERNEL, "-initrd", lab.staging / "initramfs.cpio.gz",
        "-append", f"console=ttyS0 quiet loglevel=3 panic=1 net.ifnames=0 alchemy.role={role} alchemy.node={node} alchemy.delay={delay}",
        "-virtfs", f"local,path={lab.staging / 'lab'},mount_tag=lab,security_model=none,readonly=on",
        "-virtfs", f"local,path={identity},mount_tag=identity,security_model=none,readonly=on",
        "-netdev", f"tap,id=labnet,ifname=tap{node},script=no,downscript=no",
        "-device", f"virtio-net-pci,netdev=labnet,mac=52:54:00:23:87:{node:02x}",
    ]
    if disk:
        args.extend(["-drive", f"if=virtio,format=raw,file={disk},cache=none"])
    return args


async def ready(process, log, pattern, timeout=60):
    deadline = monotonic() + timeout
    while process.returncode is None and monotonic() < deadline:
        text = log.read_text(errors="replace") if log.exists() else ""
        if re.search(r"Kernel panic|initdb: error|(?:bind|listen)\(.*Address already in use", text):
            raise RuntimeError(text[-3500:])
        if match := re.search(pattern, text):
            return match
        await asyncio.sleep(0.05)
    raise RuntimeError(log.read_text(errors="replace")[-3500:])


@asynccontextmanager
async def node(lab, cpus, node_id, role, *, disk=None, attempt=0):
    log = lab.output / f"{role}-{node_id}-{attempt}.log"
    log.touch()
    args = vm_arguments(lab, node_id, cpus, role, log, disk)
    with log.with_suffix(".errors").open("wb") as errors:
        process = await asyncio.create_subprocess_exec(*args, stdin=subprocess.DEVNULL,
                                                       stdout=errors, stderr=errors)
        try:
            marker = "alchemy database ready" if disk else r'"owner":"([0-9a-f]{32})","worker":"ready"'
            match = await ready(process, log, marker)
            yield process, match[1] if not disk else None, log
        finally:
            if process.returncode is None:
                process.terminate()
                await asyncio.wait_for(process.wait(), 6)


@asynccontextmanager
async def gateway(directory, keys, role, port):
    directory.mkdir(mode=0o700)
    socket = directory / ".s.PGSQL.5432"
    identity = keys / role
    destination = (f"OPENSSL:10.87.0.10:{port},verify=1,commonname=alchemy-database,"
                   f"cert={identity / 'peer.crt'},key={identity / 'peer.key'},cafile={identity / 'ca.crt'}")
    process = await asyncio.create_subprocess_exec("socat", f"UNIX-LISTEN:{socket},fork,mode=0600", destination)
    try:
        deadline = monotonic() + 5
        while not socket.is_socket() and process.returncode is None and monotonic() < deadline:
            await asyncio.sleep(0.025)
        assert socket.is_socket()
        yield directory
    finally:
        if process.returncode is None:
            process.terminate()
            await asyncio.wait_for(process.wait(), 5)


async def node_loss(lab, stack, cluster, workers, pairs, started, report):
    when = started + lab.workload.warmup + lab.workload.loss_at
    await asyncio.sleep(max(0, when - monotonic()))
    lease_counts = dict(line.split("|") for line in cluster.sql("""
        SELECT lease_owner, count(*) FROM synapse_runs
        WHERE state = 'running' GROUP BY lease_owner;
        """, read_only=True).splitlines())
    slot = max(range(len(workers)), key=lambda index: int(lease_counts.get(workers[index][1], 0)))
    process, owner, _log = workers[slot]
    at = capacity.database_time(cluster)
    process.kill()
    await process.wait()
    assert process.returncode == -signal.SIGKILL
    restart = monotonic() + lab.workload.restart_after
    abandoned = cluster.sql("""
        SELECT run_id FROM synapse_runs
        WHERE state = 'running' AND lease_owner = :'owner' ORDER BY run_id;
        """, variables=(("owner", owner),), read_only=True).splitlines()
    report["outage"] = {"owner": owner, "stopped_at_ms": at, "abandoned": abandoned}
    assert abandoned
    await asyncio.sleep(max(0, restart - monotonic()))
    report["outage"]["restart_requested_at_ms"] = capacity.database_time(cluster)
    workers.append(await stack.enter_async_context(node(lab, pairs[slot], 11 + slot, "worker", attempt=1)))
    report["outage"]["restarted_at_ms"] = capacity.database_time(cluster)


def worker_observations(workers):
    observations = {}
    for _, owner, log in workers:
        text = log.read_text()
        samples = list(map(float, re.findall(r"time=([0-9.]+) ms", text)))
        assert len(samples) == 24, {"worker": owner, "rtt_ms": samples}
        rss = list(map(int, re.findall(r"VmHWM:\s+([0-9]+) kB", text)))
        assert rss and max(rss) < 4 * 1024**2
        observations[owner] = {"ping_ms": samples, "peak_rss_kib": max(rss)}
    return observations


async def calibrate_network(workers, report):
    await asyncio.gather(*[
        ready(process, log, "alchemy network calibrated", timeout=90) for process, _, log in workers
    ])
    report["initial_network"] = worker_observations(workers)


async def trial(lab, disk, cpu, report):
    pairs = [cpu[index:index + 2] for index in (2, 4, 6)]
    report["workers"] = {"vcpus": 2, "ram_mib": 4096, "cpu_pairs": pairs, "slots": 8}
    report["postgresql"] = {"vcpus": 4, "ram_mib": 8192, "cpus": cpu[8:12], "ssd_bytes": disk.stat().st_size,
                            "version": subprocess.check_output(["pg_config", "--version"], text=True, timeout=10).strip()}
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(node(lab, cpu[8:12], 10, "database", disk=disk))
        admin_socket = await stack.enter_async_context(gateway(disk.parent / "admin", lab.certificates, "observer", 4244))
        client_socket = await stack.enter_async_context(gateway(disk.parent / "client", lab.certificates, "worker", 4243))
        pg_bin = Path(subprocess.check_output(["pg_config", "--bindir"], text=True, timeout=10).strip())
        cluster = Cluster(pg_bin, admin_socket)
        assert cluster.sql("SHOW listen_addresses;", read_only=True) == ""
        cluster.sql((lab.staging / "synapse/priv/submissions.sql").read_text(encoding="utf8"))
        workers = await asyncio.gather(*[
            stack.enter_async_context(node(lab, pair, 11 + index, "worker"))
            for index, pair in enumerate(pairs)
        ])

        command = [lab.staging / "lab/synapse", "stdio-queue", client_socket,
                   capacity.WORKSPACE, "actor", *capacity.CAPABILITIES]
        wire = await stack.enter_async_context(start_probe(command, lab.output))
        meta = await initialize_tools(wire, MODERN, TOOLS)
        start = monotonic() + 0.1
        pending = {}
        report["workload_started_at_ms"] = capacity.database_time(cluster)
        print(f"{lab.output.name} submitting the workload", flush=True)
        async with asyncio.TaskGroup() as group:
            group.create_task(capacity.submit(wire, meta, pending, start, lab.workload))
            group.create_task(capacity.collect(wire, pending, report))
            group.create_task(node_loss(lab, stack, cluster, workers, pairs, start, report))
            group.create_task(calibrate_network(workers, report))
        assert not pending
        for _ in range(80):
            if cluster.sql("SELECT count(*) FROM synapse_runs WHERE state IN ('running','queued');",
                           read_only=True) == "0":
                break
            await asyncio.sleep(0.25)
        else:
            raise AssertionError("The admitted runs did not drain before reconciliation")
        report["worker_nodes"] = worker_observations(workers)
        report["network_target_met"] = all(
            max(worker["ping_ms"]) < 2.0 for worker in report["worker_nodes"].values()
        )
        report["ledger"] = capacity.ledger(cluster, timeout=75)
        capacity.verify(report)
        assert await wire.finish() == (b"", b"")


async def run_trials(options):
    verify_namespace(options.host_network)
    subprocess.run(["ip", "link", "add", "br-lab", "type", "bridge"], check=True, timeout=5)
    subprocess.run(["ip", "addr", "add", "10.87.0.1/24", "dev", "br-lab"], check=True, timeout=5)
    subprocess.run(["ip", "link", "set", "br-lab", "up"], check=True, timeout=5)
    for guest in (10, 11, 12, 13):
        tap = f"tap{guest}"
        subprocess.run(["ip", "tuntap", "add", "dev", tap, "mode", "tap"], check=True, timeout=5)
        subprocess.run(["ip", "link", "set", tap, "master", "br-lab", "up"], check=True, timeout=5)
    options.output.mkdir(mode=0o700)
    os.umask(0o077)
    workload, trials = (REHEARSAL, 1) if options.rehearsal else (REFERENCE, 3)
    cpu = sorted(os.sched_getaffinity(0))
    assert len(cpu) >= 12, "The reference layout needs twelve logical CPUs including the load client"
    report_machine = runner_configuration()
    os.sched_setaffinity(0, cpu[:2])
    manifest_path = options.packages / MANIFEST
    manifest = json.loads(manifest_path.read_bytes())
    product = manifest["packages"]["synapse"]
    build_digest = checksum(options.staging / "lab/synapse")
    assert product["members"]["bin/synapse"]["sha256"] == build_digest
    schema_digest = checksum(options.staging / "synapse/priv/submissions.sql")
    storage = subprocess.check_output(
        ["findmnt", "-n", "-o", "SOURCE,FSTYPE", "--target", options.database_scratch], text=True, timeout=10,
    ).strip()
    for index in range(trials):
        directory = options.output / f"trial-{index + 1}"
        directory.mkdir()
        report = {
            "trial": index + 1, "mode": "rehearsal" if options.rehearsal else "reference",
            "passed": False, "scheduler_targets_met": False, "runner": report_machine,
            "kernel_sha256": checksum(KERNEL), "initramfs_sha256": checksum(options.staging / "initramfs.cpio.gz"),
            "source_commit": manifest["source_commit"], "manifest_sha256": checksum(manifest_path),
            "build_sha256": build_digest, "schema_sha256": schema_digest, "harness_commit": commit(REPOSITORY),
            "rate_per_second": capacity.RATE,
            "harness_sha256": {name: checksum(Path(__file__).with_name(name))
                               for name in ("run.py", "stage.py", "guest-init.sh")},
            "observer_sha256": checksum(Path(capacity.__file__)),
            "warmup_seconds": workload.warmup, "seconds": workload.seconds, "submissions": [],
            "database_storage": storage,
        }
        try:
            with TemporaryDirectory(prefix="synapse-kvm-reference-", dir=options.database_scratch) as tmp:
                scratch = Path(tmp)
                keys = scratch / "identities"
                keys.mkdir()
                provision_identity(keys)
                disk = scratch / "database.raw"
                with disk.open("xb") as out:
                    out.truncate(DISK_BYTES)
                subprocess.run(["mkfs.ext4", "-q", "-F", disk], check=True, timeout=20)
                await trial(Lab(directory, options.staging, keys, workload), disk, cpu, report)
            report["scheduler_targets_met"] = True
            report["passed"] = report["network_target_met"]
            print(json.dumps({"trial": report["trial"], "passed": report["passed"], **report["summary"]}), flush=True)
        except Exception as failure:
            report["failure"] = {"kind": type(failure).__name__, "detail": repr(failure)[:4096]}
            if isinstance(failure, subprocess.CalledProcessError) and isinstance(failure.stderr, str):
                report["failure"]["diagnostic"] = failure.stderr[-2048:]
            raise
        finally:
            with (directory / "result.json").open("w", encoding="utf8") as file:
                json.dump(report, file)
                file.write("\n")
        if not report["passed"]:
            return 1
    return 0


def launch(options):
    if not __debug__:
        raise RuntimeError("The qualification checks require Python assertions")
    device = subprocess.check_output(
        ["findmnt", "-n", "-o", "SOURCE", "--target", options.database_scratch], text=True, timeout=10,
    ).strip().partition("[")[0]
    rotational = subprocess.check_output(["lsblk", "-dn", "-o", "ROTA", device], text=True, timeout=10).strip()
    if rotational != "0" or shutil.disk_usage(options.database_scratch).free < DISK_BYTES:
        raise RuntimeError("The database scratch directory needs sufficient local SSD space")
    manifest = verify(options.packages)
    options.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="alchemy-synapse-guest-", dir=options.output.parent) as tmp:
        staging = Path(tmp)
        extracted = staging / "synapse"
        check_package(options.packages, manifest, "synapse", extracted)
        stage_init(staging)
        stage_runtime(staging, extracted / "bin/synapse")
        command = [
            "systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect",
            "--property=MemoryMax=22G", "--property=MemorySwapMax=0", "--property=RuntimeMaxSec=7200",
            "/usr/bin/env", f"PATH={os.environ['PATH']}", "LC_ALL=C.UTF-8", "PYTHONDONTWRITEBYTECODE=1",
            "PYTHONOPTIMIZE=0",
            "ERL_FLAGS=-no_dot_erlang +fnu +S 2:2 +SDcpu 1 +SDio 1 +A 2",
            "unshare", "--user", "--map-root-user", "--net", "--pid", "--fork", "--mount-proc", "--kill-child",
            sys.executable, Path(__file__).resolve(), options.packages, "--output", options.output,
            "--database-scratch", options.database_scratch, "--staging", staging,
            "--host-network", str(Path("/proc/self/ns/net").stat().st_ino),
        ]
        if options.rehearsal:
            command.append("--rehearsal")
        return subprocess.run(command, timeout=7_300).returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", type=Path)
    parser.add_argument("--output", type=Path, default=Path("dist/syn-3-reference"))
    parser.add_argument("--database-scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--rehearsal", action="store_true")
    parser.add_argument("--staging", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--host-network", type=int, help=argparse.SUPPRESS)
    options = parser.parse_args()
    options.packages = options.packages.resolve()
    options.output = options.output.resolve()
    options.database_scratch = options.database_scratch.resolve()
    raise SystemExit(
        asyncio.run(run_trials(options)) if options.host_network is not None else launch(options)
    )
