"""Synthetic acceptance vectors for v1 Synapse run artifacts."""

import json

from demo import fixtures


def agent_run_envelopes():
    entries = fixtures()
    fixture = entries["art_agent"]
    source, report = fixture["input_ids"]
    payload = fixture["payload"]
    encoded = json.dumps(fixture).encode()
    yield "naive-fixture", True, encoded
    yield "fixed-fixture", True, json.dumps(entries["art_agent_fixed"]).encode()

    for seed in range(1, 7):
        for name, input_id, output_id in (
            ("named-ids", f"trace-{seed}", f"report-{seed}"),
            ("short-ids", str(seed), chr(ord("A") + seed)),
            ("long-ids", str(seed) + "t" * 63, str(seed) + "r" * 63),
            ("case-sensitive-ids", f"Evidence_{seed}", f"evidence_{seed}"),
        ):
            item = {**fixture, "artifact_id": f"agent-{name}-{seed}", "run_id": f"run_{seed}",
                    "input_ids": [input_id, output_id], "payload": {**payload, "output_id": output_id}}
            yield f"{name}-{seed}", True, json.dumps(item).encode()

    yield "short-envelope-ids", True, json.dumps({**fixture, "artifact_id": "_", "run_id": "-"}).encode()
    yield "long-envelope-ids", True, json.dumps({**fixture, "artifact_id": "a" * 64,
                                               "run_id": "r" * 64}).encode()
    yield "escaped-output-id", True, encoded.replace(
        b'"output_id": "art_report"', br'"output_id": "\u0061rt_report"', 1,
    )

    for name, field, value in (
        ("wrong-kind", "kind", "incident_report"),
        ("wrong-producer", "producer", "blackbox"),
        ("future-version", "schema_version", 2),
        ("decimal-version", "schema_version", 1.0),
        ("boolean-version", "schema_version", True),
        ("empty-artifact-id", "artifact_id", ""),
        ("overlong-run-id", "run_id", "r" * 65),
        ("nonstring-run-id", "run_id", 1),
        ("self-source", "artifact_id", source),
        ("self-report", "artifact_id", report),
        ("no-input-ids", "input_ids", []),
        ("missing-report-id", "input_ids", [source]),
        ("extra-input-id", "input_ids", [source, report, "unrelated"]),
        ("duplicate-input-ids", "input_ids", [report, report]),
        ("swapped-input-ids", "input_ids", [report, source]),
        ("string-input-ids", "input_ids", report),
        ("path-source-id", "input_ids", ["../trace", report]),
        ("unicode-source-id", "input_ids", ["tracé", report]),
        ("newline-source-id", "input_ids", ["trace\n", report]),
        ("boolean-source-id", "input_ids", [True, report]),
        ("extra-envelope-field", "extra", None),
        ("null-payload", "payload", None),
        ("missing-output-id", "payload", {"state": "succeeded"}),
        ("missing-state", "payload", {"output_id": report}),
        ("positional-payload", "payload", ["succeeded", report]),
    ):
        yield name, False, json.dumps({**fixture, field: value}).encode()

    for name, field, value in (
        ("running-state", "state", "running"),
        ("failed-state", "state", "failed"),
        ("cancelled-state", "state", "cancelled"),
        ("nonstring-state", "state", True),
        ("source-as-output", "output_id", source),
        ("undeclared-output", "output_id", "other_report"),
        ("null-output", "output_id", None),
        ("extra-payload-field", "prompt", "synthetic-marker"),
    ):
        item = {**fixture, "payload": {**payload, field: value}}
        yield name, False, json.dumps(item).encode()

    yield "missing-input-ids", False, json.dumps({key: value for key, value in fixture.items()
                                                 if key != "input_ids"}).encode()
    envelope_fields = (
        "schema_version", "kind", "artifact_id", "run_id", "producer", "input_ids", "payload",
    )
    yield "positional-envelope", False, json.dumps([fixture[key] for key in envelope_fields]).encode()
    yield "duplicate-input-ids-field", False, encoded.replace(
        b'"input_ids":', br'"\u0069nput_ids": ["art_source", "art_report"], "input_ids":', 1,
    )
    yield "duplicate-output-id-field", False, encoded.replace(
        b'"output_id":', br'"\u006futput_id": "art_report", "output_id":', 1,
    )
    yield "trailing-json", False, encoded + b" true"
    yield "envelope-size-limit", True, encoded.ljust(1_048_576)
    yield "envelope-over-size-limit", False, encoded.ljust(1_048_577)
