"""Recompute M5 capacity checks from frozen reports without starting a server."""
from hashlib import sha256
from math import ceil, isfinite

from bench_entropy_qualification import FIXTURE_SHA256
from package_candidates import require
from test_blackbox_accuracy import CORPUS_SHA256, REVISION, SEED, corpus, encode, score


def measured(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def quantiles(samples):
    values = list(samples)
    require(values and all(map(measured, values)), "Missing or invalid timing samples")
    values.sort()
    return {f"p{rank}": values[ceil(len(values) * rank / 100) - 1] for rank in (50, 95, 99)}


def reference(report):
    runner = report["runner"]
    cores = runner["cpu_affinity"]
    require(report["reference_runner"] is True and report["smoke"] is False
            and len(cores) == len(set(cores)) == 4 and all(type(cpu) is int and cpu >= 0 for cpu in cores)
            and runner["cgroup_limits_bytes"] == {"memory.max": 8 * 1024**3, "memory.swap.max": 0},
            "Unexpected reference configuration")


def check_case(row, case):
    source, rule, fixture = case["source"], case["rule"], case["fixture"]
    digest = sha256(encode(fixture)).hexdigest()
    require(row["source"] == source and row["rule"] == rule and row["label"] == case["label"]
            and row["fixture_sha256"] == digest, "Observation differs from frozen case")
    observation = row["observation"]
    if rule == "duplicate_commit":
        events = fixture["payload"]["events"]
        findings = observation["findings"]
        refs = [ref for finding in findings for ref in finding["evidence"]]
        expected = "positive" if findings else "ambiguous" if observation["gaps"] else "negative"
        require(all(finding["rule"] == rule for finding in findings), "Wrong trace rule")
    else:
        require(observation["source_sha256"] == digest, "Investigation used a different source")
        refs = observation["evidence"]
        if rule == "deployment_regression":
            events = fixture["cohorts"] + fixture["deployments"]
            expected = {"correlated": "positive", "no_finding": "negative", "abstained": "ambiguous"}[
                observation["status"]]
        else:
            events = fixture["samples"]
            findings = observation["findings"]
            require(all(finding["evidence"] == refs for finding in findings), "Queue citations changed")
            positive = any(finding["rule"] == rule for finding in findings)
            expected = "ambiguous" if observation["status"] == "gap" else "positive" if positive else "negative"
    seqs = {event["seq"] for event in events}
    require(row["predicted"] == expected and (expected != "positive" or refs)
            and len(refs) == row["evidence_total"] == row["evidence_resolved"]
            and all(ref["source_id"] == source and ref["seq"] in seqs for ref in refs),
            "Unresolved citation or different classification")


def accuracy(report):
    cases = list(corpus())
    labels = encode({"revision": REVISION, "seed": SEED, "cases": cases}) + b"\n"
    require(report["smoke"] is False and report["seed"] == SEED and report["revision"] == REVISION
            and report["corpus_sha256"] == sha256(labels).hexdigest() == CORPUS_SHA256,
            "Held-out corpus mismatch")
    rows = report["observations"]
    for row, case in zip(rows, cases, strict=True):
        check_case(row, case)
    scores = score(rows)
    require(scores == report["scores"] and all(item["passed"] for item in scores.values()),
            "Blackbox rule accuracy mismatch")
    return {"cases": len(rows), "abstentions": sum(rule["abstentions"] for rule in scores.values()),
            "citations": sum(rule["resolved_references"] for rule in scores.values())}


def blackbox(report):
    reference(report)
    size = 256 * 1024**2
    require(report["passed"] is True and report["records"] == 200_000 and report["source_bytes"] == size
            and report["trial_count"] == len(report["cold"]) == 3, "Incomplete Blackbox import")
    services = [{"records": 20_000, "service_alias": f"application_{i:02d}"} for i in range(10)]
    for trial in report["cold"]:
        summary = trial["summary"]
        require(summary["source_sha256"] == report["source_sha256"] and summary["input_bytes"] == size
                and summary["indexed_records"] == 200_000 and summary["services"] == services
                and 0 < trial["elapsed_seconds"] <= 60 and 0 < trial["peak_rss_kib"] < 1024**2
                and 0 < trial["peak_index_bytes"] < 2 * 1024**3, "Invalid cold investigation")
    for key in ("oversized", "deep_frame", "unregistered"):
        require(report[key]["staging_removed"] is True and report[key]["code"] == "invalid_input",
                "Missing rejected-input cleanup")
    readers, queries = report["readers"], report["queries"]
    # The generator assigns each of eight readers every eighth 40-record page.
    pages = {(i % 8, i * 12_031 % (200_000 - 40)) for i in range(12_000)}
    require(report["oversized"]["input_bytes"] > 512 * 1024**2
            and readers["requests"] == len(queries) == len(pages) == 12_000
            and {(row["reader"], row["ordinal"]) for row in queries} == pages
            and 0 < readers["peak_rss_kib"] < 1024**2, "Incomplete reader coverage")
    p95 = quantiles(row["elapsed_ms"] for row in queries)["p95"]
    require(p95 == report["reader_p95_ms"] < 250, "Blackbox page latency mismatch")
    return {"queries": len(queries), "p95_ms": p95, "peak_reader_rss_kib": readers["peak_rss_kib"],
            "cold_seconds": [trial["elapsed_seconds"] for trial in report["cold"]]}


def entropy(report):
    reference(report)
    cold, warm = report["cold_trials"], report["warm_queries"]
    require(report["passed"] is True and report["fixture_sha256"] == FIXTURE_SHA256
            and report["fixture_bytes"] == 50 * 1024**2
            and report["fixture_shape"] == {"files": 5000, "modules": 10000, "edges": 40000}
            and len(cold) == 30 and len(warm) == len({query["report_id"] for query in warm}) == 100
            and report["warmup_requests"] == 4, "Incomplete Entropy fixture or coverage")
    for i, query in enumerate(warm):
        require(query["diff_id"] == f"edit{i % 2}" and query["affected_nodes"] == 98,
                "Unexpected impact query")
    cold_p95 = quantiles(row["elapsed_ms"] for row in cold)["p95"]
    warm_p95 = quantiles(row["elapsed_ms"] for row in warm)["p95"]
    peak = max(row["peak_rss_kib"] for row in cold)
    require(peak == report["cold_peak_rss_kib"] <= 1024**2 and all(row["peak_rss_kib"] > 0 for row in cold)
            and cold_p95 == report["cold_p95_ms"] <= 15_000 and warm_p95 == report["warm_p95_ms"] <= 250,
            "Unexpected Entropy performance")
    return {"cold_p95_ms": cold_p95, "warm_p95_ms": warm_p95, "cold_peak_rss_kib": peak}


def entropy_soak(report):
    waves = report["waves"]
    cancel = report["cancellation"]["cancel_delay_ms"]
    require(report["passed"] is True and report["fixture_sha256"] == FIXTURE_SHA256
            and report["target_seconds"] == 3600 and measured(report["elapsed_seconds"])
            and report["elapsed_seconds"] >= 3600
            and report["admission"] == {"accepted": 4, "refused_busy": 8, "excess_queued": 0}
            and measured(cancel) and cancel <= 2000 and report["cancellation"]["callback_poll"] == 80,
            "Incomplete Entropy pressure drill")
    for i, wave in enumerate(waves):
        diff = "rust_edit" if i % 3 == 2 else f"edit{i % 2}"
        require(wave["diff_id"] == diff and len(wave["latency_ms"]) == 4
                and all(map(measured, wave["latency_ms"])) and 0 < wave["peak_rss_kib"] <= 1024**2,
                "Incomplete Entropy wave")
    # Two anchor impact reports precede the mixed workload.
    require(len(waves) >= 3 and len({row["report_id"] for row in waves}) == len(waves)
            and report["sealed_reports"] == len(waves) + 2 and report["published_after_stop"] == 0
            and report["peak_rss_kib"] == max(row["peak_rss_kib"] for row in waves),
            "Inconsistent Entropy soak totals")
    return {"waves": len(waves), "cancel_ms": cancel, "peak_rss_kib": report["peak_rss_kib"]}
