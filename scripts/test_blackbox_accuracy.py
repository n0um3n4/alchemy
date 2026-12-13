"""Score the frozen Blackbox cases through the installed candidate."""

import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from blackbox_held_out import CLASSES, REVISION, RULES, SEED, corpus, encode
from test_blackbox import EXECUTABLE, MODERN, ROOT, TOOLS, call, initialize_tools, run, start_probe
from test_m4_compat import commit


CORPUS_SHA256 = "ad5bc17a47e57ae0864a759272f5cd4239dc39cbe6c5f7f201eff24ac6f75b7a"
BATCH = 4


async def trace(cwd, state, source):
    async with start_probe([EXECUTABLE, "stdio", state, "lab"], cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        summary = await call(wire, meta, 4, "blackbox_investigate", {"source_id": source})
        report = run(cwd, "report", state, "lab", summary["report_id"])
        assert report["input_ids"] == [source]
        report = report["payload"]
        resolved = []
        refs = [ref for finding in report["findings"] for ref in finding["evidence"]]
        for number, ref in enumerate(refs, 5):
            resolved.append(await call(wire, meta, number, "blackbox_evidence", {
                "report_id": summary["report_id"], **ref,
            }))
        if resolved:
            assert all(row["event"] == "committed" for row in resolved)
            assert len({row["attempt"] for row in resolved}) == 2
            assert len({row["operation_id"] for row in resolved}) == 1
        assert summary["finding_count"] == len(report["findings"])
        assert summary["gap_count"] == len(report["gaps"])
        assert await wire.finish() == (b"", b"")
    label = "positive" if report["findings"] else ("ambiguous" if report["gaps"] else "negative")
    return label, refs, resolved, report


def evaluate(cwd, case):
    state = cwd / "state"
    cwd.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    fixture = cwd / "fixture.json"
    data = encode(case["fixture"])
    fixture.write_bytes(data)
    rule, source, label = (case[key] for key in ("rule", "source", "label"))
    info = {"rule": rule, "source": source, "label": label, "fixture_sha256": sha256(data).hexdigest()}
    try:
        if rule == "duplicate_commit":
            run(cwd, "import-trace", state, "lab", fixture)
            predicted, refs, resolved, details = asyncio.run(trace(cwd, state, source))
            original = case["fixture"]["payload"]["events"]
        else:
            kind = "deployment" if rule == "deployment_regression" else "queue"
            manifest = run(cwd, "import-" + kind, state, "lab", source, fixture)
            details = run(cwd, kind, state, "lab", source, *case["options"])
            assert manifest["source_sha256"] == details["source_sha256"] == info["fixture_sha256"]
            if kind == "deployment":
                predicted = {"correlated": "positive", "no_finding": "negative", "abstained": "ambiguous"}[
                    details["status"]
                ]
                refs = details["evidence"]
                original = case["fixture"]["cohorts"] + case["fixture"]["deployments"]
            else:
                found = {item["rule"] for item in details["findings"]}
                predicted = "ambiguous" if details["status"] == "gap" else (
                    "positive" if rule in found else "negative"
                )
                refs = details["evidence"]
                assert all(item["evidence"] == refs for item in details["findings"])
                original = case["fixture"]["samples"]
            resolved = [run(cwd, kind + "-evidence", state, "lab", source, str(ref["seq"])) for ref in refs]
        by_seq = {row["seq"]: row for row in original}
        matching = sum(ref["source_id"] == row["source_id"] == source
                       and ref["seq"] == row["seq"]
                       and {key: val for key, val in row.items() if key != "source_id"} == by_seq[row["seq"]]
                       for ref, row in zip(refs, resolved, strict=True))
        assert predicted != "positive" or refs
        return {**info, "predicted": predicted, "evidence_total": len(refs), "evidence_resolved": matching,
                "observation": details}
    except (AssertionError, KeyError, RuntimeError, TimeoutError, TimeoutExpired, ValueError) as exc:
        return {**info, "predicted": "error", "evidence_total": 0, "evidence_resolved": 0,
                "failure": str(exc)[:1_000]}


def score(results):
    summary = {}
    for rule in RULES:
        rows = [row for row in results if row["rule"] == rule]
        counts = Counter((row["label"], row["predicted"]) for row in rows)
        ambiguous = sum(value for (label, _), value in counts.items() if label == "ambiguous")
        positives = sum(value for (label, _), value in counts.items() if label == "positive")
        predicted = sum(value for (_, guess), value in counts.items() if guess == "positive")
        correct = counts[("positive", "positive")]
        precision = correct / predicted if predicted else 0
        recall = correct / positives
        abstentions = counts[("ambiguous", "ambiguous")]
        evidence = sum(row["evidence_total"] for row in rows)
        resolved = sum(row["evidence_resolved"] for row in rows)
        failures = [row["source"] for row in rows
                    if row["label"] != row["predicted"] or row["evidence_total"] != row["evidence_resolved"]]
        summary[rule] = {
            "matrix": {label: {guess: counts[(label, guess)] for guess in ("positive", "negative", "ambiguous", "error")}
                       for label, _ in CLASSES},
            "precision": precision, "recall": recall, "ambiguous_cases": ambiguous, "abstentions": abstentions,
            "evidence_references": evidence, "resolved_references": resolved, "contradictions": failures,
            "passed": precision >= 0.95 and recall >= 0.90 and abstentions == ambiguous
            and evidence == resolved and all(row["predicted"] != "error" for row in rows),
        }
    return summary


def main(output, smoke):
    cases = list(corpus())
    labels = encode({"revision": REVISION, "seed": SEED, "cases": cases}) + b"\n"
    assert sha256(labels).hexdigest() == CORPUS_SHA256
    output.mkdir(parents=True, exist_ok=True)
    if smoke:
        cases = [case for case in cases if case["source"].endswith("_0")]
    else:
        (output / "bbx-3-held-out.json").write_bytes(labels)
    with TemporaryDirectory(prefix="alchemy-bbx-accuracy-") as tmp, ThreadPoolExecutor(BATCH) as pool:
        observations = list(pool.map(lambda case: evaluate(Path(tmp) / case["source"], case), cases))
    scores = score(observations)
    report = {
        "source_commit": commit(ROOT), "build_sha256": sha256(EXECUTABLE.read_bytes()).hexdigest(),
        "corpus_sha256": CORPUS_SHA256, "revision": REVISION, "seed": SEED,
        "smoke": smoke, "scores": scores, "observations": observations,
    }
    filename = "bbx-3-accuracy-smoke.json" if smoke else "bbx-3-accuracy.json"
    (output / filename).write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    for rule, result in scores.items():
        print(rule, result["precision"], result["recall"], result["resolved_references"], result["contradictions"])
    assert all(rule["passed"] for rule in scores.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("dist"))
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    main(args.output, args.smoke)
