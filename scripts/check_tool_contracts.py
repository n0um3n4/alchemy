"""Check proposed tool arguments and results against the RFCs and synthetic examples."""

import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator
from referencing import Registry

from check_fixture_data import SENTINEL, scan

ROOT = Path(__file__).resolve().parents[1]
SUMMARY_BYTES = 16 * 1024
REGRESSION_BYTES = 8 * 1024
INVALID_VALUES = {
    "#/$defs/id": ("", "../fixture", "opaque\n", "a" * 65, 1),
    "#/$defs/cursor": ("", "page\n2", "a" * 513, None),
    "#/$defs/module": ("", "Inventory/Worker", "Inventory.Worker\n", "A" * 129, 1),
    "#/$defs/sequence": (0, -1, 1.5, True, 2**53),
    "#/$defs/seed": (-1, 0.5, True, 2**32),
    "#/$defs/variant": ("other", False),
}


def documented_calls(root):
    names, calls = set(), []
    for path in sorted((root / "docs/servers").glob("*/RFC.md")):
        prefix = path.parent.name + "_"
        body = path.read_text(encoding="utf8")
        names.update(re.findall(rf"^\| `({prefix}[a-z0-9_]+)` \|", body, re.M))
        for block in re.findall(r"^```json\n(.*?)^```$", body, re.M | re.S):
            example = json.loads(block)
            name = example.get("name") if isinstance(example, dict) else None
            if isinstance(name, str) and name.startswith(prefix):
                names.add(name)
                calls.append((name, example.get("arguments"), path))

    path = root / "docs/operations/integration.md"
    for name, args in re.findall(r"`([a-z][a-z0-9_]*)\((\{[^`\n]*\})\)`", path.read_text(encoding="utf8")):
        calls.append((name, json.loads(args), path))
    return names, calls


def expect(validator, value, accepted, label):
    if validator.is_valid(value) != accepted:
        outcome = "accept" if accepted else "reject"
        raise ValueError(f"{label}: expected schema to {outcome} the value")


def invalid_object(schema, example):
    yield "extra property", {**example, "unexpected": True}
    yield "array", [example]
    yield "null", None
    for field in schema.get("required", ()):
        yield f"missing {field}", {key: value for key, value in example.items() if key != field}
    for field, definition in schema.get("properties", {}).items():
        for index, value in enumerate(INVALID_VALUES.get(definition.get("$ref"), ())):
            yield f"invalid {field} {index + 1}", {**example, field: value}


def check_product_inputs(root):
    directory = root / "contracts/v1"
    catalog = json.loads((directory / "tool-inputs.json").read_text(encoding="utf8"))
    examples = json.loads((directory / "tool-input-examples.json").read_text(encoding="utf8"))
    if catalog["schema_version"] != 1:
        raise ValueError("Expected the v1 tool input catalog")

    names, calls = documented_calls(root)
    schemas = catalog["tools"]
    missing, extra = sorted(names - schemas.keys()), sorted(schemas.keys() - names)
    if missing or extra:
        raise ValueError(f"Tool names differ from the product RFCs (missing {missing}, extra {extra})")
    if examples.keys() != schemas.keys():
        raise ValueError("Tool examples and input schemas cover different names")

    validators = {}
    valid_count = invalid_count = 0
    for name, schema in schemas.items():
        if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
            raise ValueError(f"{name}: expected a closed argument object")
        required = set(schema.get("required", ()))
        properties = set(schema.get("properties", {}))
        if not required <= properties:
            raise ValueError(f"{name}: required arguments lack property schemas")
        materialized = {**schema, "$defs": catalog["$defs"]}
        Draft202012Validator.check_schema(materialized)
        validator = Draft202012Validator(materialized, registry=Registry())
        validators[name] = validator
        if not examples[name]:
            raise ValueError(f"{name}: missing a synthetic example")
        for index, arguments in enumerate(examples[name], 1):
            expect(validator, arguments, True, f"{name} example {index}")
            valid_count += 1
        example_fields = [set(arguments) for arguments in examples[name]]
        if required not in example_fields or properties not in example_fields:
            raise ValueError(f"{name}: examples must cover required-only and all arguments")
        for label, arguments in invalid_object(schema, examples[name][0]):
            expect(validator, arguments, False, f"{name} {label}")
            invalid_count += 1

    for name, arguments, path in calls:
        if name not in validators:
            raise ValueError(f"{path.relative_to(root)}: unknown tool {name}")
        expect(validators[name], arguments, True, f"{path.relative_to(root)} {name}")
        if arguments not in examples[name]:
            raise ValueError(f"{path.relative_to(root)}: {name} call missing from the wire corpus")
    return len(schemas), valid_count + len(calls), invalid_count


def check_probe_schema(root):
    probe = json.loads((root / "contracts/v1/probe-tool.json").read_text(encoding="utf8"))
    for field in ("inputSchema", "outputSchema"):
        Draft202012Validator.check_schema(probe[field])


def unexpected_diagnostics(value):
    if isinstance(value, dict):
        yield {**value, "raw_diagnostic": SENTINEL.decode("ascii")}
        for key, child in value.items():
            for invalid in unexpected_diagnostics(child):
                yield {**value, key: invalid}
    elif isinstance(value, list):
        for index, child in enumerate(value):
            for invalid in unexpected_diagnostics(child):
                yield [*value[:index], invalid, *value[index + 1:]]


def summary_fits(result, limit):
    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return len(encoded.encode("utf8")) <= limit


def result_boundary_cases(tools):
    scenarios = tools["ackcident_list_scenarios"][1]["scenarios"]
    yield "ackcident_list_scenarios", "too many scenarios", {"scenarios": scenarios * 101}, False

    run, _, reduction, _ = tools["ackcident_status"]
    yield "ackcident_status", "four deliveries", {**run, "attempt_count": 4}, False
    yield "ackcident_status", "history without attempts", {**run, "attempt_count": 0}, False
    yield "ackcident_status", "missing status details", {"run_id": "run_1", "state": "running"}, False
    yield "ackcident_status", "mixed status details", {**run, "reduction": reduction["reduction"]}, False
    yield "ackcident_status", "too many trials", {
        **reduction, "reduction": {**reduction["reduction"], "trials": 9},
    }, False

    manifest = tools["ackcident_export_regression"][0]
    yield "ackcident_export_regression", "uppercase digest", {**manifest, "fixture_sha256": "A" * 64}, False
    yield "ackcident_export_regression", "unfixed variant", {**manifest, "variant": "naive"}, False
    yield "ackcident_export_regression", "wrong effect count", {**manifest, "expected_effects": 2}, False

    verdict = tools["paradox_check"][0]
    yield "paradox_check", "wrong model reason", {**verdict, "model": "register_v1"}, False
    violation, _, _, _, interrupted = tools["paradox_explain"]
    yield "paradox_explain", "short witness", {**violation, "witness_op_ids": ["op_1"]}, False
    yield "paradox_explain", "duplicate witnesses", {**violation, "witness_op_ids": ["op_1", "op_1"]}, False
    yield "paradox_explain", "wrong verification procedure", {
        **violation, "verification": "verify_register_history",
    }, False
    yield "paradox_explain", "interrupted with witness", {**interrupted, "witness_op_ids": ["r"]}, False
    yield "paradox_explain", "interrupted marked satisfied", {**interrupted, "verdict": "satisfied"}, False
    for counter, over_limit in (("expanded_states", 100_001), ("scratch_bytes", 64 * 1024 * 1024 + 1)):
        yield "paradox_explain", f"{counter} above charge limit", {
            **interrupted, "budget": {**interrupted["budget"], counter: over_limit},
        }, False

    event = tools["blackbox_timeline"][0]["events"][0]
    events = [{**event, "seq": seq} for seq in range(1, 102)]
    yield "blackbox_timeline", "full page", {"events": events[:100]}, True
    yield "blackbox_timeline", "oversized page", {"events": events}, False
    yield "blackbox_timeline", "uncertain ordering marked certain", {
        "events": [{**event, "ordering": "incomparable"}],
    }, False

    impact = tools["entropy_impact"][0]
    yield "entropy_impact", "complete despite unresolved edge", {**impact, "coverage": "complete"}, False
    path = tools["entropy_explain"][0]
    yield "entropy_explain", "empty known path", {**path, "path": []}, False
    yield "entropy_explain", "unknown with path", {**path, "status": "no_known_path"}, False
    coupling = tools["entropy_coupling"][0]
    yield "entropy_coupling", "ranking without touches", {**coupling, "touches": 0}, False
    yield "entropy_coupling", "zero denominator", {
        **coupling, "ranking": [{**coupling["ranking"][0], "union_touches": 0}],
    }, False

    succeeded, running, _ = tools["synapse_status"]
    yield "synapse_status", "running with final artifact", {**running, "artifact_id": "art_agent"}, False
    yield "synapse_status", "missing final artifact", {
        key: value for key, value in succeeded.items() if key != "artifact_id"
    }, False
    yield "synapse_status", "too many steps", {**running, "steps": running["steps"] * 17}, False
    yield "synapse_status", "too many attempts", {
        **running, "steps": [{**running["steps"][0], "attempt_count": 4}],
    }, False


def check_fixture_projections(root, tools):
    def fixture(artifact_id):
        path = root / "examples/duplication" / f"{artifact_id}.json"
        return json.loads(path.read_text(encoding="utf8"))

    def expect_projection(tool, fields):
        if not any(all(row.get(key) == value for key, value in fields.items()) for row in tools[tool]):
            raise ValueError(f"{tool}: example does not match the duplication fixture")

    for suffix in ("", "_fixed"):
        verdict = fixture(f"art_verdict{suffix}")
        payload = verdict["payload"]
        summary = {key: payload[key] for key in ("model", "verdict", "reason")}
        summary["verdict_id"] = verdict["artifact_id"]
        expect_projection("paradox_check", summary)
        expect_projection("paradox_explain", {
            **summary,
            "history_id": verdict["input_ids"][0],
            "witness_op_ids": payload["witness_op_ids"],
        })

        report = fixture(f"art_report{suffix}")
        expect_projection("blackbox_investigate", {
            "report_id": report["artifact_id"],
            "finding_count": len(report["payload"]["findings"]),
            "gap_count": len(report["payload"]["gaps"]),
        })

    history = fixture("art_history")
    trace = fixture("art_source")
    expect_projection("ackcident_status", {
        "run_id": history["run_id"],
        "attempt_count": len(history["payload"]["operations"]),
        "history_id": history["artifact_id"],
        "trace_id": trace["artifact_id"],
    })
    observed_commit = trace["payload"]["events"][-1]
    expect_projection("blackbox_evidence", {"source_id": trace["artifact_id"], **observed_commit})

    impact = fixture("art_impact")
    expect_projection("entropy_impact", {
        "report_id": impact["artifact_id"],
        **{key: impact["payload"][key] for key in ("coverage", "unresolved_edges", "suggested_scenarios")},
    })
    agent = fixture("art_agent")
    expect_projection("synapse_status", {
        "run_id": agent["run_id"],
        "state": agent["payload"]["state"],
        "artifact_id": agent["artifact_id"],
    })


def check_product_results(root):
    directory = root / "contracts/v1"
    input_catalog = json.loads((directory / "tool-inputs.json").read_text(encoding="utf8"))
    catalog = json.loads((directory / "tool-results.json").read_text(encoding="utf8"))
    path = directory / "tool-result-examples.json"
    data = path.read_bytes()
    scan(data, path.name)
    examples = json.loads(data)
    if catalog["schema_version"] != 1:
        raise ValueError("Expected the v1 tool result catalog")
    if catalog["tools"].keys() != input_catalog["tools"].keys() or catalog["tools"].keys() != examples["tools"].keys():
        raise ValueError("Tool arguments, results and result examples cover different names")
    if input_catalog["$defs"].keys() & catalog["$defs"].keys():
        raise ValueError("Tool result definitions must preserve the shared argument definitions")

    definitions = {**input_catalog["$defs"], **catalog["$defs"]}
    schemas = {**catalog["tools"], "error": catalog["error"]}
    cases = {**examples["tools"], "error": examples["errors"]}
    validators = {}
    accepted = rejected = 0
    for name, schema in schemas.items():
        if schema.get("type") != "object":
            raise ValueError(f"{name}: expected an object result for MCP 2025-11-25")
        if not cases[name]:
            raise ValueError(f"{name}: missing a synthetic result")
        materialized = {**schema, "$defs": definitions}
        Draft202012Validator.check_schema(materialized)
        validator = Draft202012Validator(materialized, registry=Registry())
        validators[name] = validator

        limit = REGRESSION_BYTES if name == "ackcident_export_regression" else SUMMARY_BYTES
        for index, result in enumerate(cases[name], 1):
            label = f"{name} result {index}"
            expect(validator, result, True, label)
            if not summary_fits(result, limit):
                raise ValueError(f"{label}: encoded summary exceeds {limit} bytes")
            accepted += 1
            for invalid in unexpected_diagnostics(result):
                expect(validator, invalid, False, f"{label} with a raw diagnostic")
                rejected += 1

        # An admission result may share the same closed schema across several tools.
        shape = schema if "properties" in schema else definitions[schema["$ref"].removeprefix("#/$defs/")]
        for label, invalid in invalid_object(shape, cases[name][0]):
            expect(validator, invalid, False, f"{name} result {label}")
            rejected += 1

    for name, label, result, valid in result_boundary_cases(examples["tools"]):
        expect(validators[name], result, valid, f"{name} {label}")
        accepted += int(valid)
        rejected += int(not valid)

    code_schema = catalog["error"]["properties"]["code"]
    mcp_rfc = (root / "docs/rfc/001-mcp.md").read_text(encoding="utf8")
    table = mcp_rfc.partition("| Domain code |")[2].split("\n\n", 1)[0]
    codes = set(re.findall(r"`([a-z_]+)`", table))
    if codes != set(code_schema["enum"]) or codes != {row["code"] for row in examples["errors"]}:
        raise ValueError("Tool errors and examples must cover every RFC domain code")
    retry_advice = set(catalog["error"]["properties"]["retry"]["enum"])
    for error in examples["errors"]:
        for wrong_retry in sorted(retry_advice - {error["retry"]}):
            expect(validators["error"], {**error, "retry": wrong_retry}, False, f"{error['code']} retry advice")
            rejected += 1

    manifest = {**cases["ackcident_export_regression"][0], "retained_steps": [
        f"step_{index:059d}" for index in range(130)
    ]}
    edge = cases["entropy_explain"][0]["path"][0]
    path_result = {"status": "path_found", "path": [
        {**edge, "from": f"Example.Module{index}", "to": f"Example.Module{index + 1}"} for index in range(200)
    ]}
    for name, result, limit in (
        ("ackcident_export_regression", manifest, REGRESSION_BYTES),
        ("entropy_explain", path_result, SUMMARY_BYTES),
    ):
        expect(validators[name], result, True, f"{name} oversized but schema-valid result")
        if summary_fits(result, limit):
            raise ValueError(f"{name}: expected the encoded byte cap to reject the oversized summary")
        rejected += 1

    check_fixture_projections(root, examples["tools"])
    return len(catalog["tools"]), accepted, rejected


if __name__ == "__main__":
    tools, accepted, rejected = check_product_inputs(ROOT)
    check_probe_schema(ROOT)
    print(f"Checked {tools} proposed tool inputs against {accepted} accepted and {rejected} rejected cases.")
    tools, accepted, rejected = check_product_results(ROOT)
    print(f"Checked {tools} proposed tool outputs and the shared error against "
          f"{accepted} accepted and {rejected} rejected cases.")
