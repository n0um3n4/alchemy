"""Recalculate ACKcident qualification results from archived synthetic observations."""
import math


BACKENDS = ("otp", "rabbitmq")
SCENARIOS = ("no_fault", "worker_crash_before_commit", "worker_crash_after_commit",
             "worker_crash_after_ack")
CELLS = tuple((scenario, variant) for scenario in SCENARIOS for variant in ("naive", "idempotent"))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def natural(value):
    return type(value) is int and value >= 0


def counts(cell):
    """RFC ACK-001 orders the columns as attempts, acknowledgements and new reservations."""
    scenario, variant = CELLS[cell]
    retry = scenario in ("worker_crash_before_commit", "worker_crash_after_commit")
    duplicate = scenario == "worker_crash_after_commit" and variant == "naive"
    return [2 if retry else 1, 1, 2 if duplicate else 1]


def check_counts(actual, expected):
    require(actual == expected and all(natural(n) for n in actual), "Unexpected durable counts")


def check_run(row, seen):
    run = row["run_id"]
    require(isinstance(run, str) and run and run not in seen, "Missing or repeated run ID")
    seen.add(run)
    require(row["history_id"] == run + "_history" and row["trace_id"] == run + "_trace",
            "Evidence belongs to another run")
    cell = CELLS.index((row["scenario"], row["variant"]))
    require(row["state"] == "completed" and natural(row["attempt_count"])
            and row["attempt_count"] == counts(cell)[0], "Incomplete case or wrong attempt count")
    require(natural(row["seed"]), "Invalid case seed")
    return cell


def check_matrix(rows, seen, *, group=None, backend=None):
    # Replies may arrive out of order. Each trial needs a unique cell and seed.
    expected = {(cell, seed) for cell in range(8) for seed in range(125)}
    prefix = f"{group}_{backend}_" if group else ""
    for row in rows:
        cell = check_run(row, seen)
        seed = row["seed"]
        require((cell, seed) in expected and row["key"] == f"{prefix}case_{cell}_{seed}",
                "Repeated or unexpected matrix case")
        expected.remove((cell, seed))
        require(natural(row["elapsed_ms"]), "Invalid case latency")
        if group:
            require(row["group"] == group and row["backend"] == backend and row["elapsed_ms"] <= 30000,
                    "Unexpected rollback case")
        else:
            check_counts(row["database_counts"], counts(cell))
            require(row["matched"] is True, "Recorded mismatch")
    require(not expected, "Missing matrix cases")


def check_build(report, image):
    require(report["source_commit"] == image["source_commit"]
            and report["build_sha256"] == {"controller": image["controller_sha256"],
                                           "worker": image["worker_sha256"]},
            "Workload differs from the candidate build")


def capacity(report, image):
    check_build(report, image)
    runner = report["runner"]
    cpus = runner["cpu_affinity"]
    require(len(cpus) == 4 and all(natural(cpu) for cpu in cpus) and len(set(cpus)) == 4
            and runner["cgroup_limits_bytes"] == {"memory.max": 8 * 1024**3, "memory.swap.max": 0},
            "Unexpected reference CPU or memory allocation")
    require(report["concurrency"] == 4 and report["trials_per_cell"] == 125
            and report["quantile_method"] == "nearest rank"
            and set(report["runs"]) == set(report["summaries"]) == set(BACKENDS),
            "Wrong workload or missing backend")
    seen, results = set(), {}
    for backend in BACKENDS:
        data = report["runs"][backend]
        require(data["maximum_observed_active"] == 4 and data["active_after_eof"] == 0,
                "Admission or drain mismatch")
        cold = ["database_setup_ms", "discovery_ms"]
        if backend == "rabbitmq":
            require(data.get("remaining_broker_queues") == 0, "Missing or failed broker cleanup")
            cold.append("broker_start_ms")
        peak = data["controller_peak_rss_kib"]
        require(natural(peak) and peak > 0 and all(natural(data[name]) for name in cold),
                "Invalid memory or cold timing")
        warmup = data["warmup"]
        require(len(warmup) == 4 and {row["key"] for row in warmup} == {f"warm_{i}" for i in range(4)},
                "Incomplete warmup")
        for row in warmup:
            check_counts(row["database_counts"], counts(check_run(row, seen)))
            require(row["matched"] is True and natural(row["elapsed_ms"]), "Invalid warmup")
        check_matrix(data["cases"], seen)
        times = sorted(row["elapsed_ms"] for row in data["cases"])
        latency = {f"p{q}": times[math.ceil(len(times) * q / 100) - 1] for q in (50, 95, 99)}
        require(latency["p95"] <= 5000 and latency["p99"] <= 10000 and times[-1] <= 30000,
                "Reference latency limit exceeded")
        summary = {"recorded_trials": len(times), "completed_trials": len(times), "mismatches": 0,
                   "unmatched_database_runs": [], "maximum_ms": times[-1], "latency_ms": latency, "passed": True}
        require(report["summaries"][backend] == summary, "Reported summary differs from observations")
        results[backend] = {**summary, "controller_peak_rss_kib": peak, **{key: data[key] for key in cold}}
    return results


def check_audit(audit, size):
    require(audit["runs_reconciled"] == size and audit["mismatched_runs"] == []
            and all(natural(audit[key]) and audit[key] == 0 for key in ("active_leases", "connections")),
            "Incomplete reconciliation or leaked resources")


def check_restart(row, index, seen):
    run = row["run_id"]
    require(isinstance(run, str) and run and run not in seen, "Repeated interrupted run")
    seen.add(run)
    before = index % 4 < 2
    require(row["backend"] == BACKENDS[index % 2] and row["phase"] == ("running" if before else "reconciling"),
            "Incorrect interruption boundary")
    expected = [1, 0, 0] if before else [1, 1, 1]
    check_counts(row["database_counts"], expected)
    check_counts(row["expected_counts"], expected)
    require(row["status"] == {"run_id": run, "state": "failed", "attempt_count": 0}
            and row["failure_code"] == "needs_review", "Unobserved outcome must remain unresolved")
    require(natural(row["recovery_ms"]) and row["recovery_ms"] <= 60_000
            and all(natural(row[key]) and row[key] == 0 for key in ("open_connections", "remaining_queues")),
            "Interrupted run exceeded recovery or cleanup limits")


def soak(report, image):
    check_build(report, image)
    elapsed = report["elapsed_seconds"]
    require(report["smoke"] is False and report["passed"] is True and "failure" not in report
            and report["target_seconds"] == 7200 and report["target_restarts"] == len(report["restarts"]) == 20
            and type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 7200,
            "Incomplete two-hour soak")
    seen = set()
    for index, row in enumerate(report["restarts"]):
        check_restart(row, index, seen)
    # Each consecutive pair of waves covers both backends for one boundary.
    rows = report["cases"]
    require(len(rows) >= 16 and len(rows) % 2 == 0, "Missing soak coverage")
    expected = {(wave, variant) for wave in range(len(rows) // 2) for variant in range(2)}
    for row in rows:
        cell = check_run(row, seen)
        wave, variant = row["seed"], cell % 2
        require((wave, variant) in expected and row["key"] == f"wave_{wave}_{variant}"
                and row["backend"] == BACKENDS[wave % 2] and cell // 2 == wave // 2 % 4
                and natural(row["elapsed_ms"]), "Invalid soak wave")
        expected.remove((wave, variant))
    check_audit(report["audit"], len(seen))
    times = [row["recovery_ms"] for row in report["restarts"]]
    return {"elapsed_seconds": elapsed, "completed": len(rows), "interrupted": len(times),
            "minimum_recovery_ms": min(times), "maximum_recovery_ms": max(times), "reconciled": len(seen)}
