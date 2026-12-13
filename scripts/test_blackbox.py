"""Test offline Blackbox imports, ordering, redaction, and the standalone MCP process."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from test_ack_lab import ROOT

sys.path.insert(0, str(ROOT / "probes"))
from check_stdio import (LEGACY, MODERN, PRODUCT_TOOLS, check_tool_failure,
                         initialize_tools, start_probe)
from jsonschema import Draft202012Validator


EXECUTABLE = ROOT / "elixir/blackbox/blackbox"
TOOLS = {name: PRODUCT_TOOLS[name] for name in (
    "blackbox_investigate", "blackbox_timeline", "blackbox_evidence", "blackbox_compare",
)}
MARKERS = ("synthetic_body_marker", "synthetic_stack_marker",
           "synthetic_resource_marker", "synthetic_deployment_marker")


def run(cwd, *args, error=None, executable=EXECUTABLE):
    response = subprocess.run([executable, *args], cwd=cwd, capture_output=True, timeout=10)
    assert all(marker.encode() not in response.stdout + response.stderr for marker in MARKERS)
    if error:
        assert response.returncode == 1 and not response.stdout
        assert json.loads(response.stderr)["code"] == error
        return None
    assert response.returncode == 0 and not response.stderr, response
    return json.loads(response.stdout)


def check_otlp(cwd, state):
    trace = "a" * 32
    parent = "1" * 16
    log = {"observedTimeUnixNano": "110", "traceId": trace, "body": {"stringValue": MARKERS[0]}}
    span = {"traceId": trace, "spanId": parent, "startTimeUnixNano": "100", "endTimeUnixNano": "170",
            "events": [{"name": MARKERS[1]}]}
    fixture = {
        "resourceLogs": [{"resource": {"attributes": [{"key": "test", "value": {"stringValue": MARKERS[2]}}]},
                          "scopeLogs": [{"logRecords": [log, log, {**log, "traceId": "bad"}]}]}],
        "resourceSpans": [{"scopeSpans": [{"spans": [
            span, {**span, "spanId": "2" * 16, "parentSpanId": parent,
                   "startTimeUnixNano": "90", "endTimeUnixNano": "120"},
            {**span, "spanId": "3" * 16},
            {**span, "spanId": "0" * 16},
        ]}]}],
        "deploymentNote": MARKERS[3],
    }
    path = cwd / "otlp.json"
    encoded = json.dumps(fixture).encode()
    path.write_bytes(encoded)
    manifest = run(cwd, "import-otlp", state, "lab", "otlp_sample", path)
    assert manifest["counts"] == {"accepted": 4, "rejected": 2, "deduplicated": 1}
    assert manifest["source_sha256"] == hashlib.sha256(encoded).hexdigest()
    index = run(cwd, "index", state, "lab", "otlp_sample")
    assert index["records"][0]["event_ns"] is None and index["records"][0]["observed_ns"] == "110"
    assert index["records"][2]["parent_span_id"] == parent
    assert run(cwd, "order", state, "lab", "otlp_sample", "4", "5", "20") == {"ordering": "before"}
    assert run(cwd, "order", state, "lab", "otlp_sample", "4", "6", "20") == {"ordering": "incomparable"}
    assert run(cwd, "order", state, "lab", "otlp_sample", "4", "5", "20", "right-first") == {
        "ordering": "conflict", "gap": "inconsistent_sequence",
    }
    path.write_bytes(encoded + b" invalid")
    run(cwd, "import-otlp", state, "lab", "bad_import", path, error="invalid_input")
    run(cwd, "index", state, "lab", "bad_import", error="unavailable_reference")
    assert all(marker.encode() not in (state / "blackbox.sqlite").read_bytes() for marker in MARKERS)
    return manifest


async def call(wire, meta, number, name, args, error=None):
    response = await wire.request(number, "tools/call", {**meta, "name": name, "arguments": args})
    if error is not None:
        await check_tool_failure(wire, response, error, "resolve_reference" if error == "unavailable_reference"
                                 else "correct_request")
        return None
    result = response["result"]
    assert result["isError"] is False, result
    value = result["structuredContent"]
    Draft202012Validator(TOOLS[name]["outputSchema"]).validate(value)
    return value


async def exercise(version):
    with TemporaryDirectory(prefix="alchemy-blackbox-") as directory:
        cwd = Path(directory).resolve()
        state = cwd / "state"
        state.mkdir(mode=0o700)
        manifest = check_otlp(cwd, state)
        reports = []
        for fixture in ("art_source", "art_source_fixed"):
            run(cwd, "import-trace", state, "lab", ROOT / f"examples/duplication/{fixture}.json")
        async with start_probe([EXECUTABLE, "stdio", state, "lab"], cwd) as wire:
            meta = await initialize_tools(wire, version, TOOLS)
            for index, (fixture, report) in enumerate((
                ("art_source", "art_report"), ("art_source_fixed", "art_report_fixed"),
            )):
                result = await call(wire, meta, 4 + index * 3, "blackbox_investigate", {"source_id": fixture})
                report_id = result["report_id"]
                assert result["finding_count"] == (1 if index == 0 else 0)
                timeline = await call(wire, meta, 5 + index * 3, "blackbox_timeline", {"report_id": report_id})
                assert [event["seq"] for event in timeline["events"]] == [1, 2, 3, 4]
                event = await call(wire, meta, 6 + index * 3, "blackbox_evidence",
                                   {"report_id": report_id, "source_id": fixture, "seq": 4})
                assert event["event"] == ("committed" if index == 0 else "deduplicated")
                stored = run(cwd, "report", state, "lab", report_id)
                expected = json.loads((ROOT / f"examples/duplication/{report}.json").read_bytes())
                assert stored["input_ids"] == [fixture] and stored["payload"] == expected["payload"]
                reports.append(stored)
            await call(wire, meta, 10, "blackbox_investigate", {"source_id": "../fixture.json"}, "unavailable_reference")
            await call(wire, meta, 11, "blackbox_investigate",
                       {"source_id": "art_source", "payload": MARKERS[0]}, "invalid_input")
            assert all(marker not in event.get("text", "") for marker in MARKERS
                       for event in wire.events if event["stream"] != "stdin")
            assert await wire.finish() == (b"", b"") and wire.process.returncode == 0
        async with start_probe([EXECUTABLE, "stdio", state, "elsewhere"], cwd) as other:
            meta = await initialize_tools(other, version, TOOLS)
            await call(other, meta, 4, "blackbox_investigate",
                       {"source_id": "art_source"}, "unavailable_reference")
            assert await other.finish() == (b"", b"") and other.process.returncode == 0
        return {"protocol_version": version, "manifest": manifest,
                "reports": reports, "wire_responses": [e for e in wire.events if e["stream"] != "stdin"]}


async def main(output):
    cases = []
    for version in (MODERN, LEGACY):
        cases.append(await exercise(version))
        print(f"Blackbox {version}: golden evidence, sealed OTLP import, ordering and four redaction controls passed")
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({"cases": cases}, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Save sanitized evidence and wire responses")
    asyncio.run(main(parser.parse_args().output))
