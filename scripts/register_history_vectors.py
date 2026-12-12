"""Synthetic single-register envelope vectors derived from the Paradox RFC."""

from copy import deepcopy
import json
import re

from jsonschema import Draft202012Validator

from demo import ROOT


SCHEMA = ROOT / "contracts/v1/register-history.schema.json"
MAX_TICK = 2**53 - 1
MAX_BYTES = 1024 * 1024


def register_history_envelopes():
    rfc = (ROOT / "docs/servers/paradox/RFC.md").read_text(encoding="utf8")
    example, = [payload for block in re.findall(r"```json\n(.*?)\n```", rfc, re.S)
                if (payload := json.loads(block)).get("model") == "register_v1"]
    baseline = {
        "schema_version": 1, "kind": "history", "artifact_id": "register_case",
        "run_id": "synthetic_register", "producer": "ackcident", "payload": example,
    }
    shape = json.loads(SCHEMA.read_bytes())
    Draft202012Validator.check_schema(shape)
    validator = Draft202012Validator(shape)

    def case(label, accepted, envelope, *, schema_accepts=None):
        expected = accepted if schema_accepts is None else schema_accepts
        if validator.is_valid(envelope) != expected:
            raise ValueError(f"{label}: register history schema disagrees with the expected shape")
        return label, accepted, json.dumps(envelope).encode()

    def with_payload(**changes):
        return {**baseline, "payload": {**example, **changes}}

    def with_operation(index, **changes):
        operations = deepcopy(example["operations"])
        operations[index].update(changes)
        return with_payload(operations=operations)

    for offset, value in enumerate((-2**31, -1, 0, 5, 2**31 - 1)):
        for variant in ("ordered", "overlapping", "incomplete", "aborted", "unknown"):
            envelope = with_operation(0, value=value, start_tick=offset * 10)
            first, last = envelope["payload"]["operations"]
            first["end_tick"] = offset * 10 + 1
            last.update(start_tick=offset * 10 + 2, end_tick=offset * 10 + 3, result=value)
            if variant == "overlapping":
                first["end_tick"], last["start_tick"] = last["start_tick"], first["end_tick"]
                last["result"] = 0
            elif variant == "incomplete":
                envelope["payload"]["complete"] = False
            elif variant in ("aborted", "unknown"):
                last.update(outcome=variant, result=None)
            if offset % 2:
                envelope["payload"]["operations"].reverse()
            yield case(f"{variant}-{offset}", True, envelope)

    yield case("rfc-stale-read", True, baseline)
    yield case("safe-tick-limit", True, with_operation(1, start_tick=MAX_TICK - 1, end_tick=MAX_TICK))
    operations = [{**example["operations"][1], "op_id": f"read_{index}",
                   "start_tick": 2 * index, "end_tick": 2 * index + 1} for index in range(25)]
    yield case("maximum-operation-count", True, with_payload(operations=operations[:24]))
    yield case("invalid-operation-count", False, with_payload(operations=operations))

    for label, envelope in (
        ("future-schema", {**baseline, "schema_version": 2}),
        ("wrong-producer", {**baseline, "producer": "paradox"}),
        ("wrong-kind", {**baseline, "kind": "verdict"}),
        ("path-reference", {**baseline, "artifact_id": "../synthetic"}),
        ("original-with-lineage", {**baseline, "input_ids": ["history_0"]}),
        ("wrong-model", with_payload(model="reservation_once_v1")),
        ("empty-history", with_payload(operations=[])),
        ("extra-payload-field", with_payload(extra=True)),
        ("complete-string", with_payload(complete="true")),
        ("invalid-action", with_operation(0, action="reserve")),
        ("invalid-outcome", with_operation(0, outcome="timed_out")),
        ("negative-tick", with_operation(0, start_tick=-1)),
        ("unsafe-tick", with_operation(1, end_tick=MAX_TICK + 1)),
        ("invalid-client-id", with_operation(0, client_id="")),
        ("invalid-operation-id", with_operation(0, op_id="w\n")),
        ("write-without-value", with_operation(0, value=None)),
        ("write-with-result", with_operation(0, result=1)),
        ("write-outside-range", with_operation(0, value=2**31)),
        ("read-with-value", with_operation(1, value=1)),
        ("committed-read-without-result", with_operation(1, result=None)),
        ("read-below-range", with_operation(1, result=-2**31 - 1)),
        ("read-with-boolean-result", with_operation(1, result=True)),
        ("aborted-read-with-result", with_operation(1, outcome="aborted")),
        ("unknown-read-with-result", with_operation(1, outcome="unknown")),
        ("unknown-write-with-result", with_operation(0, outcome="unknown", result=1)),
    ):
        yield case(label, False, envelope)

    for field in ("value", "result"):
        missing = deepcopy(baseline)
        del missing["payload"]["operations"][0][field]
        yield case(f"missing-{field}", False, missing)

    for label, envelope in (
        ("two-registers", with_operation(1, key="other")),
        ("duplicate-operation-id", with_operation(1, op_id="w")),
        ("duplicate-tick", with_operation(1, start_tick=2)),
        ("reversed-interval", with_operation(1, end_tick=1)),
        ("same-client-overlap", with_operation(1, client_id="a", start_tick=0)),
        ("decimal-tick", with_operation(0, start_tick=1.0)),
        ("decimal-result", with_operation(1, result=0.0)),
        ("decimal-value", with_operation(0, value=5.0)),
    ):
        yield case(label, False, envelope, schema_accepts=True)

    encoded = json.dumps(baseline).encode()
    yield "duplicate-result-key", False, encoded.replace(
        b'"result": 0', br'"result": 0, "\u0072esult": 0',
    )
    yield "signed-zero", True, encoded.replace(b'"result": 0', b'"result": -0')
    yield "byte-ceiling", True, encoded.ljust(MAX_BYTES)
    yield "over-byte-ceiling", False, encoded.ljust(MAX_BYTES + 1)
