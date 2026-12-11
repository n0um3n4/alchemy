"""Synthetic acceptance vectors for the v1 Blackbox incident report."""

from copy import deepcopy
import json

from demo import fixtures


def incident_report_envelopes():
    entries = fixtures()
    fixture = entries["art_report"]
    source = fixture["input_ids"][0]
    finding = fixture["payload"]["findings"][0]
    max_integer = 2**53 - 1

    def encode_report(findings, gaps, **header):
        entry = {**fixture, **header, "payload": {"findings": findings, "gaps": gaps}}
        return json.dumps(entry).encode()

    def finding_at(source_id, first, second):
        return {
            **finding,
            "evidence": [{"source_id": source_id, "seq": seq} for seq in (first, second)],
        }

    yield "naive-fixture", True, json.dumps(fixture).encode()
    yield "fixed-fixture", True, json.dumps(entries["art_report_fixed"]).encode()
    for seed in range(1, 7):
        parent = f"source_{seed}"
        first = 4 * seed + 1
        observed = [finding_at(parent, first, first + 3)]
        gap = [{"from": first + 1, "to": first + 2}]
        for name, findings, gaps in (
            ("empty", [], []),
            ("gap-only", [], gap),
            ("observed", observed, []),
            ("observed-with-gap", observed, gap),
        ):
            yield f"{name}-{seed}", True, encode_report(
                findings, gaps, artifact_id=f"report_{name}_{seed}",
                run_id=f"run_{seed}", input_ids=[parent],
            )

    yield "maximum-sequence", True, encode_report(
        [finding_at(source, max_integer - 1, max_integer)], [{"from": 1, "to": max_integer - 2}],
    )
    findings = [finding_at(source, 2 * n + 1, 2 * n + 2) for n in range(4096)]
    gaps = [{"from": 2 * n + 1, "to": 2 * n + 1} for n in range(4096)]
    yield "finding-count-limit", True, encode_report(findings, [])
    yield "gap-count-limit", True, encode_report([], gaps)
    yield "too-many-findings", False, encode_report([*findings, finding_at(source, 8193, 8194)], [])
    yield "too-many-gaps", False, encode_report([], [*gaps, {"from": 8193, "to": 8193}])

    for name, field, value in (
        ("wrong-kind", "kind", "verdict"),
        ("wrong-producer", "producer", "paradox"),
        ("future-version", "schema_version", 2),
        ("decimal-version", "schema_version", 1.0),
        ("bool-version", "schema_version", True),
        ("empty-artifact-id", "artifact_id", ""),
        ("long-run-id", "run_id", "r" * 65),
        ("self-parent", "input_ids", [fixture["artifact_id"]]),
        ("path-parent", "input_ids", ["../trace"]),
        ("no-parent", "input_ids", []),
        ("two-parents", "input_ids", [source, "art_source_fixed"]),
        ("extra-envelope-field", "extra", None),
        ("null-payload", "payload", None),
        ("missing-gaps", "payload", {"findings": []}),
        ("missing-findings", "payload", {"gaps": []}),
        ("extra-payload-field", "payload", {"findings": [], "gaps": [], "extra": None}),
        ("positional-payload", "payload", [[], []]),
    ):
        yield name, False, json.dumps({**fixture, field: value}).encode()

    refs = finding["evidence"]
    for name, updates in (
        ("unknown-rule", {"rule": "duplicate_delivery"}),
        ("wrong-confidence", {"confidence": "suspected"}),
        ("missing-reference", {"evidence": refs[:1]}),
        ("extra-reference", {"evidence": [*refs, {"source_id": source, "seq": 5}]}),
        ("repeated-reference", {"evidence": [refs[0], refs[0]]}),
        ("reversed-references", {"evidence": refs[::-1]}),
        ("foreign-reference", {"evidence": [refs[0], {**refs[1], "source_id": "other_trace"}]}),
        ("positional-evidence", {"evidence": [[source, 1], [source, 4]]}),
        ("extra-finding-field", {"extra": None}),
    ):
        yield name, False, encode_report([{**finding, **updates}], [])

    for name, index, field, value in (
        ("zero-reference", 0, "seq", 0),
        ("decimal-reference", 1, "seq", 4.0),
        ("boolean-reference", 0, "seq", True),
        ("unsafe-reference", 1, "seq", max_integer + 1),
        ("extra-reference-field", 1, "extra", None),
    ):
        altered = deepcopy(finding)
        altered["evidence"][index][field] = value
        yield name, False, encode_report([altered], [])

    for name, invalid_gaps in (
        ("reversed-gap", [{"from": 3, "to": 2}]),
        ("out-of-order-gaps", [{"from": 8, "to": 9}, {"from": 5, "to": 6}]),
        ("overlapping-gaps", [{"from": 5, "to": 7}, {"from": 7, "to": 9}]),
        ("zero-gap", [{"from": 0, "to": 0}]),
        ("decimal-gap", [{"from": 2.0, "to": 3}]),
        ("unsafe-gap", [{"from": 5, "to": max_integer + 1}]),
        ("first-reference-in-gap", [{"from": 1, "to": 2}]),
        ("second-reference-in-gap", [{"from": 2, "to": 4}]),
        ("extra-gap-field", [{"from": 2, "to": 3, "extra": None}]),
        ("positional-gap", [[2, 3]]),
    ):
        yield name, False, encode_report([finding], invalid_gaps)

    yield "missing-parent", False, json.dumps({key: value for key, value in fixture.items()
                                              if key != "input_ids"}).encode()
    envelope_fields = (
        "schema_version", "kind", "artifact_id", "run_id", "producer", "input_ids", "payload",
    )
    yield "positional-envelope", False, json.dumps([fixture[field] for field in envelope_fields]).encode()
    encoded = json.dumps(fixture).encode()
    yield "duplicate-reference-field", False, encoded.replace(
        b'"seq": 1', br'"seq": 1, "\u0073eq": 1', 1,
    )
    yield "duplicate-gap-field", False, encoded.replace(b'"gaps": []', br'"gaps": [], "\u0067aps": []', 1)
    yield "trailing-json", False, encoded + b" true"
    yield "envelope-size-limit", True, encoded.ljust(1_048_576)
    yield "envelope-over-size-limit", False, encoded.ljust(1_048_577)
