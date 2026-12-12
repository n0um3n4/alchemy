"""Exercise Blackbox queue findings with separate depth and retry controls."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_blackbox import MARKERS, run


def samples(depth, attempts, retries):
    return [
        {"queue": "orders", "minute": 50 + index, "seq": index + 1, "depth": queued,
         "attempts": sent, "retries": repeated, "note": MARKERS[3]}
        for index, (queued, sent, repeated) in enumerate(zip(depth, attempts, retries, strict=True))
    ]


def fixtures():
    attempts = list(range(1000, 1120, 20))
    stable_retries = list(range(100, 112, 2))
    rising_depth = list(range(70, 130, 10))
    yield "backlog", samples(rising_depth, attempts, stable_retries), ["rising_backlog"], (50, 100, 10)
    yield "burst", samples([70] * 6, attempts, list(range(100, 130, 5))), ["retry_burst"], (0, 100, 25)
    yield "exact", samples([70] * 6, attempts, list(range(100, 124, 4))), [], (0, 100, 20)
    yield "low_attempts", samples([70] * 6, list(range(100, 160, 10)), list(range(50, 80, 5))), [], (0, 50, 25)
    yield "missing", samples(rising_depth, attempts, stable_retries)[1:], [], None
    yield "reset", samples(rising_depth, [1000, 1020, 1040, 43, 63, 83], [100, 102, 104, 5, 7, 9]), [], None
    yield "inconsistent", samples(rising_depth, attempts, [100, 121, 121, 121, 121, 121]), [], None


def exercise(cwd, state):
    reports = []
    source = cwd / "samples.json"
    for label, queue, rules, totals in fixtures():
        source.write_text(json.dumps({"schema_version": 1, "samples": list(reversed(queue))}), encoding="utf8")
        manifest = run(cwd, "import-queue", state, "lab", label, source)
        result = run(cwd, "queue", state, "lab", label, "orders", "55")
        assert result["rule_revision"] == manifest["normalizer"] == "queue_samples_v1"
        assert result["source_sha256"] == manifest["source_sha256"]
        assert [finding["rule"] for finding in result["findings"]] == rules
        expected_evidence = [{"source_id": label, "seq": sample["seq"]} for sample in queue]
        assert result["evidence"] == expected_evidence
        if totals is not None:
            assert result["status"] == "observed"
            assert (result["depth_change"], result["attempts"], result["retries"]) == totals
            assert result["retry_rate_basis_points"] == totals[2] * 10_000 // totals[1]
        else:
            assert result["status"] == "gap" and "retry_rate_basis_points" not in result
            assert result["reason"] == {"missing": "missing_samples", "reset": "counter_reset",
                                        "inconsistent": "inconsistent_counters"}[label]
            if label == "missing":
                assert result["missing_minutes"] == [50]
        for finding in result["findings"]:
            assert finding["evidence"] == expected_evidence
            for reference in finding["evidence"]:
                record = run(cwd, "queue-evidence", state, "lab", label, str(reference["seq"]))
                assert record["seq"] == reference["seq"] and record["source_id"] == label
                assert record["queue"] == "orders"
        reports.append(result)

    first = next(fixtures())[1][0]
    source.write_text(json.dumps({"schema_version": 1, "samples": [first, {**first, "seq": 18}]}), encoding="utf8")
    run(cwd, "import-queue", state, "lab", "invalid", source, error="invalid_input")
    run(cwd, "queue", state, "other", "backlog", "orders", "55", error="unavailable_reference")
    assert MARKERS[3].encode() not in (state / "blackbox.sqlite").read_bytes()
    return reports


def main():
    with TemporaryDirectory(prefix="alchemy-blackbox-queue-") as temporary:
        cwd = Path(temporary).resolve()
        state = cwd / "state"
        state.mkdir(mode=0o700)
        reports = exercise(cwd, state)
    path = Path("dist/bbx-2-queue.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"reports": reports}, indent=2) + "\n", encoding="utf8")
    print("Blackbox queue: independent backlog and retry findings and missing or reset samples passed")


if __name__ == "__main__":
    main()
