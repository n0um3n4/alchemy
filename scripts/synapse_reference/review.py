"""Recalculate the Synapse reference criteria from archived trial measurements."""

import argparse
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from run import DISK_BYTES, REFERENCE, capacity

from package_candidates import MANIFEST, checksum, encoded, require, verify


def check_resources(report):
    runner, workers, database = report["runner"], report["workers"], report["postgresql"]
    cpus = runner["cpu_affinity"]
    require(isinstance(cpus, list) and len(cpus) >= 12 and all(type(cpu) is int and cpu >= 0 for cpu in cpus)
            and cpus == sorted(set(cpus)), "Invalid runner CPU affinity")
    # The launcher records affinity before reserving the first two CPUs for the load client.
    pairs = workers["cpu_pairs"]
    require(pairs == [cpus[2:4], cpus[4:6], cpus[6:8]] and database["cpus"] == cpus[8:12]
            and all(type(cpu) is int for group in [*pairs, database["cpus"]] for cpu in group),
            "Guest CPU assignments differ from the reference layout")
    limits = runner["cgroup_limits_bytes"]
    sizes = (workers["vcpus"], workers["ram_mib"], workers["slots"],
             database["vcpus"], database["ram_mib"], database["ssd_bytes"])
    require(all(type(size) is int for size in sizes) and sizes == (2, 4096, 8, 4, 8192, DISK_BYTES),
            "Invalid reference guest resources")
    memory = runner["host_memory_bytes"], limits.get("memory.max"), limits.get("memory.swap.max")
    require(all(type(size) is int for size in memory) and memory[0] >= memory[1] == 22 * 1024**3
            and memory[2] == 0, "Expected a 22 GiB lab with swap disabled")
    return {"client": cpus[:2], "workers": pairs, "postgresql": database["cpus"]}


def network_peak(report):
    initial = report["initial_network"]
    nodes = report["worker_nodes"]
    require(len(initial) == 3 and len(nodes) == 4 and initial.keys() <= nodes.keys(),
            "Expected three original workers and one replacement")
    require(report["outage"]["owner"] in initial, "The outage must stop an original worker")
    for worker in (*initial.values(), *nodes.values()):
        samples = worker["ping_ms"]
        require(isinstance(samples, list) and len(samples) == 24
                and all(type(sample) in (int, float) and isfinite(sample) and sample >= 0 for sample in samples),
                "Expected 24 recorded round trips per worker")
        require(type(worker["peak_rss_kib"]) is int and 0 < worker["peak_rss_kib"] < 4 * 1024**2,
                "Invalid worker memory measurement")
    for owner, worker in initial.items():
        require(worker["ping_ms"] == nodes[owner]["ping_ms"], "The original round-trip samples changed")
        require(worker["peak_rss_kib"] <= nodes[owner]["peak_rss_kib"], "Worker memory peak decreased")
    return max(max(worker["ping_ms"]) for worker in nodes.values())


def record_trial(report, seen):
    # Fresh guests and admissions generate new IDs. Request keys repeat by design.
    identities = {("worker", owner) for owner in report["worker_nodes"]}
    identities.update(("run", row["run_id"]) for row in report["ledger"])
    require(seen.isdisjoint(identities), "A worker or run ID was reused across reference trials")
    seen.update(identities)


def outage_timing(report):
    outage = report["outage"]
    start = report["workload_started_at_ms"] + REFERENCE.warmup * 1_000
    loss = outage["stopped_at_ms"] - start
    request = outage["restart_requested_at_ms"]
    delay = request - outage["stopped_at_ms"]
    # The runner schedules both actions in seconds. Boot time follows the restart request.
    require(loss // 1_000 == REFERENCE.loss_at, "Worker loss missed the scheduled second")
    require(delay // 1_000 == REFERENCE.restart_after, "Worker restart missed the scheduled second")
    require(request <= outage["restarted_at_ms"] < start + REFERENCE.seconds * 1_000,
            "The replacement must be ready during the workload and after the restart request")
    return {"loss_at_ms": loss, "restart_after_ms": delay}


def check_submissions(submissions, workload):
    warmup = workload.warmup * capacity.RATE
    total = warmup + workload.seconds * capacity.RATE
    require(len(submissions) == total, "Incomplete submission samples")
    expected = {f"scheduler_{i:05d}": i < warmup for i in range(total)}
    runs, refusals = set(), set()
    for sample in submissions:
        key = sample["request_key"]
        require(key in expected and sample["warmup"] is expected[key], "Unexpected request key or warm-up phase")
        del expected[key]
        for latency in (sample["submission_ms"], sample["send_delay_ms"]):
            require(type(latency) in (int, float) and isfinite(latency) and latency >= 0, "Invalid latency sample")
        require(("run_id" in sample) != ("error" in sample), "Each submission needs exactly one outcome")
        if "run_id" in sample:
            value, seen = sample["run_id"], runs
        else:
            error = sample["error"]
            require(error["code"] == "busy" and error["retry"] == "backoff", "Unexpected submission error")
            value, seen = error["correlation_id"], refusals
        require(isinstance(value, str) and value and value not in seen, "Missing or duplicate outcome ID")
        seen.add(value)


def review_trial(path, identity, seen):
    raw = path.read_bytes()
    report = json.loads(raw)
    require(all(report.get(key) == value for key, value in identity.items()),
            "The trial does not match the candidate manifest, executable and schema")
    require(report["mode"] == "reference" and report["warmup_seconds"] == REFERENCE.warmup
            and report["seconds"] == REFERENCE.seconds and report["rate_per_second"] == capacity.RATE,
            "Expected the full Synapse reference workload")
    result = {"file": str(path), "sha256": sha256(raw).hexdigest()}
    if "failure" in report:
        require(report["passed"] is False, "An incomplete trial cannot have passed")
        return {**result, "status": "incomplete", "failure_kind": report["failure"]["kind"]}

    layout = check_resources(report)
    check_submissions(report["submissions"], REFERENCE)
    summary, histograms, dispatches = (report[key] for key in ("summary", "histograms", "dispatches"))
    timing = outage_timing(report)
    recorded_recoveries = report["outage"]["recoveries_ms"]
    recorded_end = report["outage"]["ended_at_ms"]
    capacity.verify(report)
    require(report["summary"] == summary and encoded(report["histograms"]) == encoded(histograms)
            and report["dispatches"] == dispatches and report["outage"]["recoveries_ms"] == recorded_recoveries
            and report["outage"]["ended_at_ms"] == recorded_end,
            "The stored results differ from the recomputed ledger and timing results")
    peak = network_peak(report)
    network_passed = peak < 2.0
    require(report["scheduler_targets_met"] is True and report["network_target_met"] is network_passed
            and report["passed"] is network_passed, "The recorded outcome differs from the measured criteria")
    record_trial(report, seen)
    return {**result, **timing, "cpu_layout": layout,
            "status": "passed" if network_passed else "network_limit_exceeded",
            "workload_started_at_ms": report["workload_started_at_ms"], "lost_worker": report["outage"]["owner"],
            "peak_round_trip_ms": peak, "summary": summary, "recovered_claims": len(recorded_recoveries)}


def main(packages, reports):
    if not __debug__:
        raise SystemExit("The scheduler verifier requires Python assertions")
    manifest = verify(packages)
    members = manifest["packages"]["synapse"]["members"]
    identity = {"source_commit": manifest["source_commit"], "manifest_sha256": checksum(packages / MANIFEST),
                "build_sha256": members["bin/synapse"]["sha256"],
                "schema_sha256": members["priv/submissions.sql"]["sha256"]}
    results = []
    seen = set()
    for path in reports:
        try:
            result = review_trial(path, identity, seen)
        except (AssertionError, IndexError, KeyError, OSError, OverflowError, TypeError, ValueError) as error:
            result = {"file": str(path), "status": "invalid", "diagnostic": str(error) or type(error).__name__}
        results.append(result)
    passing = sum(item["status"] == "passed" for item in results)
    print(json.dumps({**identity, "trials": results, "passing_trials": passing,
                     "required_passing_trials": 3}, indent=2))
    return 0 if passing >= 3 and all(item["status"] != "invalid" for item in results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", type=Path, help="directory of the verified candidate packages")
    parser.add_argument("reports", type=Path, nargs="+", help="result.json files from the reference runner")
    args = parser.parse_args()
    raise SystemExit(main(args.packages, args.reports))
