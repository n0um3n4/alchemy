"""Reproduce the M1.3 acceptance matrix for synthetic reservation histories."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess

from demo import ROOT, fixtures


def vectors():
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


def envelope_vectors(payload_cases):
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


def compare(mode, binary, cases):
    elixir = subprocess.run(
        ["mix", "run", "--no-compile", "history_compat.exs", mode], cwd=ROOT / "elixir",
        input=b"\n".join(data for _, _, data in cases) + b"\n",
        capture_output=True, check=True, timeout=30,
    )
    statuses = elixir.stdout.splitlines()
    if elixir.stderr or len(statuses) != len(cases):
        raise SystemExit("Elixir compatibility driver returned an invalid transcript")

    failures = []
    for (name, accepted, data), status in zip(cases, statuses, strict=True):
        rust = subprocess.run([binary], input=data, capture_output=True, timeout=5)
        rust_matches = (
            rust.returncode == 0 and bool(rust.stdout) and not rust.stderr
            if accepted
            else rust.returncode == 1 and not rust.stdout and bool(rust.stderr)
        )
        elixir_matches = status == (b"accept" if accepted else b"reject")
        if not (rust_matches and elixir_matches):
            failures.append(f"{name} (expected {'accept' if accepted else 'reject'}, "
                            f"Rust exit {rust.returncode}, Elixir status {status!r})")
    if failures:
        raise SystemExit("History compatibility failures:\n" + "\n".join(failures))
    valid = sum(accepted for _, accepted, _ in cases)
    print(f"M1.3 history {mode}: Rust and Elixir matched {valid} accepted and "
          f"{len(cases) - valid} rejected vectors.")


def main():
    cases = list(vectors())
    metadata = subprocess.check_output(
        ["cargo", "metadata", "--locked", "--no-deps", "--format-version", "1"], cwd=ROOT,
    )
    debug = Path(json.loads(metadata)["target_directory"]) / "debug"
    compare("payload", debug / "alchemy-contracts", cases)
    compare("envelope", debug / "examples/history_envelope", list(envelope_vectors(cases)))


if __name__ == "__main__":
    main()
