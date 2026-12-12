"""Compare M1.3 artifact acceptance against a deterministic synthetic corpus."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import subprocess

from agent_run_vectors import agent_run_envelopes
from demo import ROOT, fixtures
from entropy_vectors import git_diff_envelopes, impact_report_envelopes
from incident_report_vectors import incident_report_envelopes


def history_payloads():
    fixture = fixtures()["art_history"]["payload"]
    for variant in ("duplicate", "dedup", "unknown", "partial", "aborted"):
        for seed in range(5):
            history = deepcopy(fixture)
            first, second = history["operations"]
            first["start_tick"], first["end_tick"] = seed, seed + 1
            second["start_tick"], second["end_tick"] = 3 * seed + 2, 3 * seed + 3
            if variant == "dedup":
                second["result"] = 0
            elif variant == "unknown":
                second.update(outcome="unknown", result=None)
            elif variant == "partial":
                history["complete"] = False
            elif variant == "aborted":
                second.update(outcome="aborted", result=0)
            if seed % 2:
                history["operations"].reverse()
            yield f"{variant}-{seed}", True, json.dumps(history).encode()

    changes = [
        ("wrong-model", ("model",), "register_v1"),
        ("complete-string", ("complete",), "true"),
        ("empty-history", ("operations",), []),
        ("wrong-operations-type", ("operations",), {}),
        ("too-many-operations", ("operations",), [fixture["operations"][0]] * 2049),
        ("extra-history-field", ("extra",), True),
        ("duplicate-operation", ("operations", 1, "op_id"), "op_1"),
        ("empty-client", ("operations", 0, "client_id"), ""),
        ("long-key", ("operations", 0, "key"), "a" * 65),
        ("unicode-key", ("operations", 0, "key"), "order_é"),
        ("path-key", ("operations", 0, "key"), "../order"),
        ("id-with-newline", ("operations", 0, "op_id"), "op_1\n"),
        ("unknown-action", ("operations", 0, "action"), "release"),
        ("negative-start", ("operations", 0, "start_tick"), -1),
        ("unsafe-end", ("operations", 1, "end_tick"), 2**53),
        ("decimal-tick", ("operations", 0, "start_tick"), 1.0),
        ("repeated-tick", ("operations", 1, "start_tick"), 2),
        ("reversed-interval", ("operations", 1, "end_tick"), 0),
        ("unknown-outcome", ("operations", 0, "outcome"), "timed_out"),
        ("unknown-with-effect", ("operations", 0, "outcome"), "unknown"),
        ("aborted-with-effect", ("operations", 0, "outcome"), "aborted"),
        ("bad-effect", ("operations", 1, "result"), 2),
        ("decimal-effect", ("operations", 1, "result"), 1.0),
        ("boolean-effect", ("operations", 1, "result"), True),
        ("extra-operation-field", ("operations", 1, "extra"), None),
    ]
    for name, path, value in changes:
        history = deepcopy(fixture)
        dest = history
        for part in path[:-1]:
            dest = dest[part]
        dest[path[-1]] = value
        yield name, False, json.dumps(history).encode()

    overlap = deepcopy(fixture)
    overlap["operations"][0]["end_tick"] = 5
    overlap["operations"][1]["client_id"] = overlap["operations"][0]["client_id"]
    yield "overlapping-client", False, json.dumps(overlap).encode()
    yield "duplicate-key", False, json.dumps(fixture).encode().replace(
        b'"op_id": "op_1"', br'"op_id": "op_1", "\u006fp_id": "op_1"'
    )
    yield "positional-history", False, json.dumps(
        [fixture[key] for key in ("model", "complete", "operations")]
    ).encode()
    operation_fields = (
        "op_id", "client_id", "key", "action", "start_tick", "end_tick", "outcome", "result",
    )
    yield "positional-operation", False, json.dumps({
        **fixture,
        "operations": [[op[key] for key in operation_fields] for op in fixture["operations"]],
    }).encode()
    yield "malformed-json", False, b"{broken_json"
    encoded = json.dumps(fixture).encode()
    yield "signed-zero-tick", True, encoded.replace(b'"start_tick": 1', b'"start_tick": -0')
    yield "signed-zero-effect", True, encoded.replace(b'"result": 1', b'"result": -0', 1)


def history_envelopes(payload_cases):
    fixture = fixtures()["art_history"]
    for index, (name, accepted, payload) in enumerate(payload_cases):
        header = {key: value for key, value in fixture.items() if key != "payload"}
        header.update(artifact_id=f"art_case_{index}", run_id=f"run_case_{index}")
        yield f"wrapped-{name}", accepted, (
            json.dumps(header).encode()[:-1] + b', "payload": ' + payload + b"}"
        )
    for name, field, value in [
        ("wrong-kind", "kind", "failure_trace"),
        ("wrong-producer", "producer", "blackbox"),
        ("future-version", "schema_version", 2),
        ("decimal-version", "schema_version", 1.0),
        ("bool-version", "schema_version", True),
        ("artifact-path", "artifact_id", "../history"),
        ("empty-run", "run_id", ""),
        ("long-run", "run_id", "a" * 65),
        ("unexpected-lineage", "input_ids", ["art_parent"]),
        ("null-payload", "payload", None),
    ]:
        yield name, False, json.dumps({**fixture, field: value}).encode()
    yield "missing-producer", False, json.dumps(
        {key: value for key, value in fixture.items() if key != "producer"}
    ).encode()
    yield "duplicate-version", False, json.dumps(fixture).encode().replace(
        b'"schema_version": 1', br'"schema_version": 1, "\u0073chema_version": 1',
    )
    envelope_fields = ("schema_version", "kind", "artifact_id", "run_id", "producer", "payload")
    yield "positional-envelope", False, json.dumps([fixture[key] for key in envelope_fields]).encode()
    max_bytes = 1_048_576
    encoded = json.dumps(fixture).encode()
    yield "envelope-size-limit", True, encoded.ljust(max_bytes)
    yield "envelope-over-size-limit", False, encoded.ljust(max_bytes + 1)


def verdict_envelopes():
    entries = fixtures()
    fixture = entries["art_verdict"]
    yield "naive-fixture", True, json.dumps(fixture).encode()
    yield "fixed-fixture", True, json.dumps(entries["art_verdict_fixed"]).encode()

    refs = (
        ("v", "r", "h", "a", "b"),
        ("VERDICT-2", "run_2", "history_2", "op_A", "op-B"),
        ("v" * 64, "r" * 64, "h" * 64, "a" * 64, "b" * 64),
        ("_", "-", "0", "x", "y"),
        ("verdict-5", "run-5", "history-5", "witness_5a", "witness_5b"),
    )
    for status, reason in (
        ("violated", "duplicate_effect"),
        ("satisfied", "no_duplicate"),
        ("inconclusive", "unknown_outcome"),
        ("inconclusive", "incomplete_history"),
        ("inconclusive", "budget_exhausted"),
    ):
        for index, (identifier, run, history, first, second) in enumerate(refs):
            payload = {
                **fixture["payload"],
                "verdict": status,
                "reason": reason,
                "witness_op_ids": [first, second] if status == "violated" else [],
            }
            entry = {**fixture, "artifact_id": identifier, "run_id": run,
                     "input_ids": [history], "payload": payload}
            yield f"{reason}-{index}", True, json.dumps(entry).encode()

    for name, field, value in (
        ("wrong-kind", "kind", "history"),
        ("wrong-producer", "producer", "ackcident"),
        ("future-version", "schema_version", 2),
        ("decimal-version", "schema_version", 1.0),
        ("bool-version", "schema_version", True),
        ("empty-artifact-id", "artifact_id", ""),
        ("long-run-id", "run_id", "r" * 65),
        ("path-parent", "input_ids", ["../history"]),
        ("self-parent", "input_ids", [fixture["artifact_id"]]),
        ("no-parent", "input_ids", []),
        ("two-parents", "input_ids", ["art_history", "art_history_fixed"]),
        ("string-parent", "input_ids", "art_history"),
        ("extra-envelope-field", "extra", False),
        ("null-payload", "payload", None),
    ):
        yield name, False, json.dumps({**fixture, field: value}).encode()

    for name, updates in (
        ("wrong-model", {"model": "register_v1"}),
        ("unknown-status", {"verdict": "success"}),
        ("unknown-reason", {"reason": "other"}),
        ("violation-with-success-reason", {"reason": "no_duplicate"}),
        ("success-with-violation-reason", {"verdict": "satisfied", "witness_op_ids": []}),
        ("success-with-witnesses", {"verdict": "satisfied", "reason": "no_duplicate"}),
        ("inconclusive-with-witnesses", {"verdict": "inconclusive", "reason": "unknown_outcome"}),
        ("violation-without-witnesses", {"witness_op_ids": []}),
        ("one-witness", {"witness_op_ids": ["op_1"]}),
        ("three-witnesses", {"witness_op_ids": ["op_1", "op_2", "op_3"]}),
        ("repeated-witness", {"witness_op_ids": ["op_1", "op_1"]}),
        ("path-witness", {"witness_op_ids": ["op_1", "../op_2"]}),
        ("boolean-witness", {"witness_op_ids": ["op_1", True]}),
        ("null-witnesses", {"witness_op_ids": None}),
        ("extra-payload-field", {"extra": 0}),
    ):
        entry = {**fixture, "payload": {**fixture["payload"], **updates}}
        yield name, False, json.dumps(entry).encode()

    yield "missing-parents", False, json.dumps(
        {key: value for key, value in fixture.items() if key != "input_ids"}
    ).encode()
    payload_fields = ("model", "verdict", "reason", "witness_op_ids")
    yield "positional-payload", False, json.dumps({
        **fixture, "payload": [fixture["payload"][key] for key in payload_fields],
    }).encode()
    envelope_fields = (
        "schema_version", "kind", "artifact_id", "run_id", "producer", "input_ids", "payload",
    )
    yield "positional-envelope", False, json.dumps([fixture[key] for key in envelope_fields]).encode()
    encoded = json.dumps(fixture).encode()
    yield "duplicate-parent-field", False, encoded.replace(
        b'"input_ids": ["art_history"]', br'"input_ids": ["art_history"], "\u0069nput_ids": ["art_history"]',
    )
    yield "duplicate-status-field", False, encoded.replace(
        b'"verdict": "violated"', br'"verdict": "violated", "\u0076erdict": "violated"',
    )
    yield "trailing-json", False, encoded + b" true"
    yield "envelope-size-limit", True, encoded.ljust(1_048_576)
    yield "envelope-over-size-limit", False, encoded.ljust(1_048_577)


def failure_trace_envelopes():
    entries = fixtures()
    fixture = entries["art_source"]
    yield "naive-fixture", True, json.dumps(fixture).encode()
    yield "fixed-fixture", True, json.dumps(entries["art_source_fixed"]).encode()

    max_integer = 2**53 - 1
    sequences = (
        (1, 2, 3, 4), (2, 3, 4, 5), (1, 3, 4, 5), (1, 2, 4, 8),
        (11, 21, 31, 41), (1, 2, 3, max_integer),
    )
    for index, ticks in enumerate(sequences):
        for event in ("committed", "deduplicated", "redelivered", "worker_crashed"):
            trace = deepcopy(fixture)
            trace["artifact_id"] = f"trace_{index}_{event}"
            rows = trace["payload"]["events"]
            for row, seq in zip(rows, ticks, strict=True):
                row["seq"] = seq
            rows[-1].update(event=event, attempt=max_integer if ticks[-1] == max_integer else 2)
            yield f"{event}-{index}", True, json.dumps(trace).encode()

    rows = fixture["payload"]["events"]
    yield "single-event", True, json.dumps({**fixture, "payload": {"events": rows[:1]}}).encode()
    repeated = [*rows[:-1], {**rows[-1], "attempt": 1}]
    yield "same-attempt", True, json.dumps({**fixture, "payload": {"events": repeated}}).encode()
    max_rows = [{**rows[1], "seq": number} for number in range(1, 4097)]
    yield "event-count-limit", True, json.dumps({**fixture, "payload": {"events": max_rows}}).encode()
    excessive = [*max_rows, {**rows[1], "seq": 4097}]
    yield "too-many-events", False, json.dumps({**fixture, "payload": {"events": excessive}}).encode()

    for name, field, value in (
        ("wrong-kind", "kind", "history"),
        ("wrong-producer", "producer", "blackbox"),
        ("future-version", "schema_version", 2),
        ("decimal-version", "schema_version", 1.0),
        ("bool-version", "schema_version", True),
        ("empty-source-id", "artifact_id", ""),
        ("path-run-id", "run_id", "../run"),
        ("long-run-id", "run_id", "r" * 65),
        ("unexpected-lineage", "input_ids", ["art_history"]),
        ("extra-envelope-field", "extra", False),
        ("null-payload", "payload", None),
        ("missing-events", "payload", {}),
        ("empty-events", "payload", {"events": []}),
        ("map-events", "payload", {"events": {}}),
        ("extra-payload-field", "payload", {"events": rows, "extra": None}),
        ("positional-payload", "payload", [rows]),
    ):
        yield name, False, json.dumps({**fixture, field: value}).encode()

    for name, index, field, value in (
        ("repeated-sequence", 1, "seq", 1),
        ("zero-sequence", 0, "seq", 0),
        ("negative-sequence", 0, "seq", -1),
        ("decimal-sequence", 0, "seq", 1.0),
        ("boolean-sequence", 0, "seq", True),
        ("unsafe-sequence", -1, "seq", max_integer + 1),
        ("zero-attempt", 0, "attempt", 0),
        ("negative-attempt", 0, "attempt", -1),
        ("decimal-attempt", 0, "attempt", 1.0),
        ("boolean-attempt", 0, "attempt", True),
        ("unsafe-attempt", -1, "attempt", max_integer + 1),
        ("unknown-event", 0, "event", "started"),
        ("object-event", 0, "event", {"committed": None}),
        ("path-operation-id", 0, "operation_id", "../order"),
        ("unicode-operation-id", 0, "operation_id", "order_é"),
        ("extra-row-field", 0, "extra", False),
    ):
        trace = deepcopy(fixture)
        trace["payload"]["events"][index][field] = value
        yield name, False, json.dumps(trace).encode()

    reordered = [rows[0], rows[2], rows[1], rows[3]]
    yield "reordered-events", False, json.dumps({**fixture, "payload": {"events": reordered}}).encode()
    yield "missing-run-id", False, json.dumps({key: value for key, value in fixture.items()
                                              if key != "run_id"}).encode()
    event_fields = ("seq", "event", "operation_id", "attempt")
    positional = [[row[field] for field in event_fields] for row in rows]
    yield "positional-events", False, json.dumps({**fixture, "payload": {"events": positional}}).encode()
    envelope_fields = ("schema_version", "kind", "artifact_id", "run_id", "producer", "payload")
    yield "positional-envelope", False, json.dumps([fixture[key] for key in envelope_fields]).encode()
    encoded = json.dumps(fixture).encode()
    yield "duplicate-sequence-field", False, encoded.replace(
        b'"seq": 1,', br'"seq": 1, "\u0073eq": 1,', 1,
    )
    yield "duplicate-version-field", False, encoded.replace(
        b'"schema_version": 1,', br'"schema_version": 1, "\u0073chema_version": 1,', 1,
    )
    yield "trailing-json", False, encoded + b" true"
    yield "envelope-size-limit", True, encoded.ljust(1_048_576)
    yield "envelope-over-size-limit", False, encoded.ljust(1_048_577)


def compare(label, mode, rust_command, cases):
    valid = sum(accepted for _, accepted, _ in cases)
    rejected = len(cases) - valid
    if min(valid, rejected) < 25:
        raise SystemExit(f"{label} requires at least 25 accepted and 25 rejected vectors")

    elixir = subprocess.run(
        ["mix", "run", "--no-compile", "artifact_compat.exs", mode], cwd=ROOT / "elixir",
        input=b"\n".join(data for _, _, data in cases) + b"\n",
        capture_output=True, check=True, timeout=30,
    )
    statuses = elixir.stdout.splitlines()
    if elixir.stderr or len(statuses) != len(cases):
        raise SystemExit("Elixir compatibility driver returned an invalid transcript")

    failures = []
    for (name, accepted, data), status in zip(cases, statuses, strict=True):
        rust = subprocess.run(rust_command, input=data, capture_output=True, timeout=5)
        accept_output = bool(rust.stdout) if mode == "history-payload" else rust.stdout == b"accept\n"
        rust_matches = (
            rust.returncode == 0 and accept_output and not rust.stderr
            if accepted
            else rust.returncode == 1 and not rust.stdout and bool(rust.stderr)
        )
        elixir_matches = status == (b"accept" if accepted else b"reject")
        if not (rust_matches and elixir_matches):
            failures.append(f"{name} (expected {'accept' if accepted else 'reject'}, "
                            f"Rust exit {rust.returncode}, Elixir status {status!r})")
    if failures:
        raise SystemExit(f"{label} compatibility failures:\n" + "\n".join(failures))
    print(f"M1.3 {label}: Rust and Elixir matched {valid} accepted and {rejected} rejected vectors.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "kind", choices=("history", "verdict", "failure_trace", "incident_report", "entropy", "agent_run"),
        nargs="?",
    )
    kind = parser.parse_args().kind
    metadata = subprocess.check_output(
        ["cargo", "metadata", "--locked", "--no-deps", "--format-version", "1"], cwd=ROOT,
    )
    debug = Path(json.loads(metadata)["target_directory"]) / "debug"
    adapter = debug / "examples/artifact_compat"
    if kind in (None, "history"):
        cases = list(history_payloads())
        compare("history payload", "history-payload", [debug / "alchemy-contracts"], cases)
        compare("history envelope", "history", [adapter, "history"], list(history_envelopes(cases)))
    if kind in (None, "verdict"):
        compare("verdict envelope", "verdict", [adapter, "verdict"], list(verdict_envelopes()))
    if kind in (None, "failure_trace"):
        compare("failure trace envelope", "failure_trace", [adapter, "failure_trace"],
                list(failure_trace_envelopes()))
    if kind in (None, "incident_report"):
        compare("incident report envelope", "incident_report", [adapter, "incident_report"],
                list(incident_report_envelopes()))
    if kind in (None, "entropy"):
        compare("Git diff envelope", "git_diff", [adapter, "git_diff"], list(git_diff_envelopes()))
        compare("impact report envelope", "impact_report", [adapter, "impact_report"],
                list(impact_report_envelopes()))
    if kind in (None, "agent_run"):
        compare("agent run envelope", "agent_run", [adapter, "agent_run"], list(agent_run_envelopes()))


if __name__ == "__main__":
    main()
