"""Replay live M4 failure traces through the qualified Blackbox capability."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import shlex
from tempfile import TemporaryDirectory

from disposable_postgres import disposable_postgres
from test_blackbox import EXECUTABLE as BBX, TOOLS as BBX_TOOLS, call as bbx_call, run as blackbox
from test_synapse import (EXECUTABLE as SYN, LEGACY, MODERN, SUBMISSION, TOOLS, call,
                          initialize_tools, poll, prepare, start_probe)
from test_synapse_blackbox import PROFILE, command, grant, incompatible, read


TRACE_MARKER = "synthetic_trace_only_blackbox_compare"


def evidence(directory):
    manifest_bytes = (directory / "m4-manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    acceptance = (directory / "m4-acceptance.json").read_bytes()
    assert sha256(acceptance).hexdigest() == manifest["evidence_sha256"]["m4-acceptance.json"]
    report = json.loads(acceptance)
    assert report["build"] == manifest["candidate"]
    assert report["trial_pairs"] == len(report["trials"]) == 30
    return report["trials"], sha256(manifest_bytes).hexdigest()


def gapped_trace(trace):
    source = "synthetic_gapped_trace"
    events = []
    for row in trace["payload"]["events"]:
        seq = row["seq"] + int(row["seq"] > 1)
        events.append({**row, "seq": seq, "operation_id": TRACE_MARKER})
    return {**trace, "artifact_id": source, "payload": {"events": events}}, {
        "findings": [{
            "rule": "duplicate_commit",
            "confidence": "observed",
            "evidence": [{"source_id": source, "seq": seq} for seq in (1, 5)],
        }],
        "gaps": [{"from": 2, "to": 2}],
    }


def record_requests(directory):
    executable = directory / "recorded_blackbox"
    requests = directory / "requests.jsonl"
    executable.write_text(
        f'#!/bin/sh\ntee -a {shlex.quote(str(requests))} | {shlex.quote(str(BBX))} "$@"\n',
        encoding="utf8",
    )
    executable.chmod(0o700)
    return executable, requests


async def direct_report(cwd, box, meta, scope, trace, expected, number):
    state = cwd / "blackbox"
    source = trace["artifact_id"]
    summary = await bbx_call(box, meta, number, "blackbox_investigate", {"source_id": source})
    report = blackbox(cwd, "report", state, scope, summary["report_id"])
    assert report["input_ids"] == [source] and report["payload"] == expected
    rows = {row["seq"]: row for row in trace["payload"]["events"]}
    for index, finding in enumerate(expected["findings"]):
        for offset, reference in enumerate(finding["evidence"]):
            resolved = await bbx_call(box, meta, number + index * 2 + offset + 1, "blackbox_evidence", {
                "report_id": summary["report_id"], **reference,
            })
            assert resolved == {**rows[reference["seq"]], "source_id": source}
    return summary, report


async def replay(cwd, cluster, scope, version, fixtures):
    cwd.mkdir(mode=0o700)
    state = cwd / "blackbox"
    state.mkdir(mode=0o700)
    inputs = [trace["artifact_id"] for trace, _ in fixtures]
    path = cwd / "trace.json"
    for trace, _ in fixtures:
        path.write_text(json.dumps(trace), encoding="utf8")
        blackbox(cwd, "import-trace", state, scope, path)

    grants = cwd / "grant.json"
    grant(grants, scope, inputs)
    downstream, requests = record_requests(cwd)
    outcomes = []
    async with start_probe([BBX, "stdio", state, scope], cwd) as box:
        bbx_meta = await initialize_tools(box, version, BBX_TOOLS)
        launch = command(downstream, "stdio", cluster, scope, state, grants, inputs)
        async with start_probe(launch, cwd) as syn:
            syn_meta = await initialize_tools(syn, version, TOOLS)
            for index, (trace, expected) in enumerate(fixtures):
                source = trace["artifact_id"]
                summary, report = await direct_report(cwd, box, bbx_meta, scope, trace,
                                                      expected, 4 + index * 4)
                args = {"profile": PROFILE, "input_id": source, "request_key": f"replay_{index}"}
                accepted = await call(syn, syn_meta, 4 + index, "synapse_submit", args)
                final = await poll(syn, syn_meta, accepted["run_id"])
                assert final["state"] == "succeeded" and final["attempt_count"] == 1, final
                stored = read("result", cluster, scope, state, grants, final["run_id"], inputs)
                output = stored["artifact"]
                assert output["artifact_id"] == final["artifact_id"]
                assert output["input_ids"] == [source, report["artifact_id"]]
                assert output["payload"]["output_id"] == report["artifact_id"]
                assert stored["result"] == summary and TRACE_MARKER not in json.dumps(stored)
                outcomes.append({"report": report, "run": output, "summary": stored["result"]})

            grant(grants, scope, inputs, enabled=False)
            await call(syn, syn_meta, 80, "synapse_submit",
                       {**args, "request_key": "revoked"}, "unavailable_reference")
            await call(syn, syn_meta, 81, "synapse_status",
                       {"run_id": final["run_id"]}, "unavailable_reference")
            assert TRACE_MARKER not in json.dumps(syn.events)
            assert await syn.finish() == (b"", b"")
        assert await box.finish() == (b"", b"")

    observed = requests.read_text(encoding="utf8")
    assert TRACE_MARKER not in observed
    calls = [row["params"] for row in map(json.loads, observed.splitlines()) if row["method"] == "tools/call"]
    verified_calls = [{"name": row["name"], "arguments": row["arguments"]} for row in calls]
    assert verified_calls == [{"name": "blackbox_investigate", "arguments": {"source_id": source}}
                              for source in inputs]
    totals = cluster.sql("""
        SELECT count(DISTINCT r.run_id), count(e.model_digest)
        FROM synapse_runs AS r JOIN synapse_events AS e USING (run_id)
        WHERE r.workspace_id = :'scope';
        """, variables=(("scope", scope),), read_only=True)
    assert totals == f"{len(inputs)}|0"
    return {"outcomes": outcomes, "downstream_calls": verified_calls,
            "revoked_calls_denied": 2, "model_dispatches": 0}


async def main(evidence_dir):
    trials, manifest_digest = evidence(evidence_dir)
    versions = []
    with disposable_postgres() as cluster, TemporaryDirectory(prefix="alchemy-m5-delegation-") as tmp:
        cwd = Path(tmp)
        prepare(cluster)
        for index, version in enumerate((MODERN, LEGACY)):
            trial = next(row for row in trials if row["protocol"] == version)
            cases = [
                (trial["ackcident"][name]["trace"],
                 trial["investigations"]["observations"][name]["report"]["payload"])
                for name in ("naive", "idempotent")
            ]
            disabled = [SYN, "stdio", cluster.socket, f"disabled_{index}", "actor", SUBMISSION["input_id"]]
            async with start_probe(disabled, cwd) as syn:
                meta = await initialize_tools(syn, version, TOOLS)
                await call(syn, meta, 4, "synapse_submit",
                           {**SUBMISSION, "profile": PROFILE, "input_id": cases[0][0]["artifact_id"]},
                           "unavailable_reference")
                await call(syn, meta, 5, "synapse_submit", {**SUBMISSION, "profile": PROFILE}, "invalid_input")
                assert await syn.finish() == (b"", b"")
            live = f"live_{index}"
            gap = f"gap_{index}"
            versions.append({"protocol": version, "m4_seed": trial["seed"], "disabled_denied": True,
                             "live": await replay(cwd / live, cluster, live, version, cases),
                             "gap_control": await replay(cwd / gap, cluster, gap, version,
                                                         [gapped_trace(cases[0][0])])})
        (cwd / "modern").mkdir(mode=0o700)
        await incompatible(cwd, cluster)
    path = Path("dist/m5-delegation.json")
    path.parent.mkdir(exist_ok=True)
    identities = {name: sha256(executable.read_bytes()).hexdigest()
                  for name, executable in (("blackbox", BBX), ("synapse", SYN))}
    path.write_text(json.dumps({"m4_manifest_sha256": manifest_digest, "build_sha256": identities,
                                "versions": versions, "incompatible_schema_denied": True},
                               indent=2) + "\n", encoding="utf8")
    print("Blackbox and Synapse: M4 witnesses, gaps, scoped dispatch and model isolation verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    asyncio.run(main(parser.parse_args().evidence))
