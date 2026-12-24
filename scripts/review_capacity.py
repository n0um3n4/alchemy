"""Recompute M5 capacity checks from frozen reports without starting a server."""
from collections import Counter
from hashlib import sha256
from math import ceil, isclose, isfinite
import re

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


# The frozen generator alternates the expected labels by history number.
WORKLOADS = {
    "reservation": (2000, 95, 150, ("violated", "duplicate_effect"), ("satisfied", "no_duplicate")),
    "register": (2000, 95, 250, ("satisfied", "legal_order"), ("violated", "no_legal_order")),
    "overlap": (200, 99, 2500, ("inconclusive", "budget_exhausted"), ("satisfied", "legal_order")),
}


def publications(count):
    return {"verdicts": count, "verdict_analyses": count, "verdict_timings": count}


def verdicts(kind, group, seen):
    size, rank, limit, even, odd = WORKLOADS[kind]
    model = "reservation_once_v1" if kind == "reservation" else "register_v1"
    labels = {f"history_{kind}_{i}": odd if i % 2 else even for i in range(size)}
    counts, inputs = Counter(), {}
    for row in group["samples"]:
        history, observed = row["history_id"], row["observed"]
        require(history in labels and row["correct"] is True and row["durable"] is True
                and tuple(row["expected"]) == (observed["verdict"], observed["reason"]) == labels.pop(history)
                and observed["model"] == row["model"] == model and observed["verdict_id"] not in seen,
                "Incorrect, repeated or missing Paradox result")
        require(0 <= row["expanded_states"] <= 100_000 and 0 <= row["scratch_bytes"] <= 64 * 1024**2
                and all(re.fullmatch("[0-9a-f]{64}", row[key]) for key in ("history_sha256", "artifact_sha256")),
                "Invalid analysis counters or digests")
        inputs[history] = row["history_sha256"]
        seen.add(observed["verdict_id"])
        counts[observed["verdict"]] += 1
    timings = quantiles(row["elapsed_ms"] for row in group["samples"])
    passed = timings[f"p{rank}"] < limit
    require(not labels and group["incorrect"] == 0 and group["verdicts"] == dict(counts)
            and group["target_ms"] == limit and group["target_percentile"] == rank
            and group["latency_ms"] == timings and group["passed"] is passed, "Incorrect Paradox summary")
    return inputs, timings[f"p{rank}"], passed


def cancellations(data):
    times = quantiles(data["samples_ms"])
    require(len(data["samples_ms"]) == 100 and data["latency_ms"] == times and times["p99"] < 100
            and data["concurrency"] == 4 and data["publications"] == publications(0)
            and data["active_permits_after_waves"] == 0 and data["passed"] is True, "Incomplete cancellation")
    return times["p99"]


def campaign(report):
    reference(report)
    require(report["concurrency"] == 4 and report["quantile_method"] == "nearest rank"
            and [trial["seed"] for trial in report["trials"]] == [519447, 519448, 519449],
            "Incorrect trial coverage")
    inputs, trials, seen = [], [], set()
    for trial in report["trials"]:
        warm, groups = trial["warmup"], trial["workloads"]
        require(warm["elapsed_seconds"] >= 60 and warm["requests"] > 0 and groups.keys() == WORKLOADS.keys(),
                "Short warmup or missing workload")
        results = {kind: verdicts(kind, group, seen) for kind, group in groups.items()}
        inputs.append({kind: data[0] for kind, data in results.items()})
        cancel = trial["cancellation"]
        peak = max(warm["peak_rss_kib"], cancel["peak_rss_kib"],
                   *(max(group["batch_peaks_kib"]) for group in groups.values()))
        passed = all(data[2] for data in results.values())
        require(0 < peak == trial["peak_rss_kib"] < 512 * 1024 and trial["passed"] is passed,
                "Incorrect trial memory or status")
        trials.append({"seed": trial["seed"], "passed": passed, "peak_rss_kib": peak,
                       "reservation_p95_ms": results["reservation"][1], "register_p95_ms": results["register"][1],
                       "overlap_p99_ms": results["overlap"][1], "cancel_p99_ms": cancellations(cancel)})
    require(report["passed"] is all(t["passed"] for t in trials), "Incorrect campaign status")
    return inputs, trials


def paradox(hosted, comparison):
    reference_inputs, trials = campaign(hosted)
    local_inputs, local = campaign(comparison)
    require(reference_inputs == local_inputs and hosted["passed"] is True, "Unequal or failed reference workload")
    return {"reference": trials, "two_core_comparison": local}


def paradox_soak(report):
    segments = report["segments"]
    require(report["passed"] is True and report["target_seconds"] == 7200 and report["elapsed_seconds"] >= 7200
            and isclose(sum(part["seconds"] for part in segments), report["elapsed_seconds"]),
            "Short Paradox soak")
    for part in segments:
        total, cancelled, retained = part["calls"], part["cancelled"], part["uncancelled"]
        require(0 < total == cancelled * 10 == retained + cancelled and part["seconds"] > 0
                and len(part["cancellation_drains"]) * 2 == cancelled
                and part["stored_rows"] == publications(retained) and sum(part["verdicts"].values()) == retained,
                "Inconsistent Paradox soak publications")
    restart = report["restart"]
    require(restart["after_kill"] == publications(0) and restart["after_retry"] == publications(1)
            and restart["retry"]["verdict"] == "violated" and restart["retry"]["reason"] == "duplicate_effect",
            "Invalid Paradox restart observations")
    return {key: sum(part[key] for part in segments) for key in ("calls", "cancelled", "uncancelled")}


def cpu_workload(row, recorded):
    ticks, rate = row["cpu_ticks"], row["ticks_per_second"]
    require(type(ticks) is int and type(rate) is int and rate > 0 and ticks >= 3600 * rate
            and row["minimum_seconds"] == 3600 and recorded["cpu_seconds"] == ticks / rate,
            "Incomplete CPU hour")
    count = row["cases"] if "cases" in row else row["trials"]
    require(type(count) is int and count > 0 and count == recorded["cases"]
            and row["workload"] == recorded["workload"] and row["failures"] == recorded["failures"] == 0,
            "Incorrect workload, case count or failure total")
    return count


def cpu_reports(bundle, suite, product, paths):
    binding = bundle.load(paths["fuzz-source-bindings.json"])
    require(binding["candidate_source"] == suite["commit"] and binding["manifest_sha256"] == suite["build_sha256"],
            "Wrong source binding")
    required = {"entropy": {"source_parsers", "registered_diffs"},
                "paradox": {"history_parsers", "verdict_transitions"}}[product]
    counts = {}
    for run in binding["same_source_inputs"][product]["runs"]:
        kind = run["workload"]
        require(kind in required and kind not in counts, "Repeated or unexpected CPU workload")
        name = paths[f"{product[:3]}-3-{kind}.json"]
        require(bundle.files[name] == run["report_sha256"], "Different CPU report")
        counts[kind] = cpu_workload(bundle.load(name), run)
    require(counts.keys() == required, "Missing CPU workload")
    return counts


def performance(bundle, suite, manifest, product, evidence):
    # Paradox places a separate package record alongside each hosted run.
    by_file = {}
    packages = set()
    for path in evidence:
        name = path.split("/")[-1]
        if name == "par-3-package.json":
            packages.add(path)
        else:
            require(name not in by_file, "Duplicate measurement report")
            by_file[name] = path
    executable = manifest["packages"][product]["members"][f"bin/{product}"]["sha256"]

    def measurement(name):
        report = bundle.load(by_file[name])
        key = "binary_sha256" if name == "ent-3-soak.json" else "build_sha256"
        require(report["source_commit"] == suite["commit"] and report[key] == executable,
                "Measurement differs from the package")
        return report

    if product == "blackbox":
        return {"capacity": blackbox(measurement("bbx-3-capacity.json")),
                "accuracy": accuracy(measurement("bbx-3-accuracy.json"))}
    cpu = cpu_reports(bundle, suite, product, by_file)
    if product == "entropy":
        return {"capacity": entropy(measurement("ent-3-performance.json")), "cpu_cases": cpu,
                "soak": entropy_soak(measurement("ent-3-soak.json"))}
    require(len(packages) == 2 and packages == {
        by_file[name].rsplit("/", 1)[0] + "/par-3-package.json"
        for name in ("par-3-qualification.json", "par-3-soak.json")}, "Missing hosted package records")
    for name in packages:
        require(bundle.load(name) == {
            "source_commit": suite["commit"], "manifest_sha256": suite["build_sha256"],
            "archive_sha256": suite["packages"]["paradox"], "build_sha256": executable,
        }, "Wrong Paradox package")
    return {"capacity": paradox(measurement("par-3-qualification.json"), measurement("par-3-two-core-lab.json")),
            "soak": paradox_soak(measurement("par-3-soak.json")), "cpu_cases": cpu}
