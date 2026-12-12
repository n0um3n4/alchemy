"""Verify the synthetic example. Run each language against its own evidence."""
from pathlib import Path
import json
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples" / "duplication"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fixtures():
    entries = {}
    for path in sorted(FIXTURES.glob("*.json")):
        obj = json.loads(path.read_text(encoding="utf8"))
        require(path.stem == obj["artifact_id"], f"wrong artifact name in {path.name}")
        entries[path.stem] = obj
    return entries


def validate_agent_run(entries, run):
    source_id, report_id = run["input_ids"]
    require(run["artifact_id"] not in run["input_ids"], "agent run references itself")
    require(run["payload"]["output_id"] == report_id, "wrong agent output")
    report = entries[report_id]
    require(entries[source_id]["kind"] == "failure_trace" and report["kind"] == "incident_report",
            "wrong agent parent kind")
    require(report["input_ids"] == [source_id], "wrong agent report source")


def validate(entries):
    from jsonschema import Draft202012Validator
    schema = json.loads((ROOT / "contracts/v1/duplication.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for key, entry in entries.items():
        require(validator.is_valid(entry), f"schema violation in {key}")
        require(all(i in entries for i in entry.get("input_ids", [])), f"missing parent of {key}")
    for entry in entries.values():
        if entry["kind"] == "agent_run":
            validate_agent_run(entries, entry)

    impact = entries["art_impact"]
    require(impact["input_ids"] == ["diff-1"], "incorrect diff")
    payload = impact["payload"]
    require("worker_crash_after_commit" in payload["suggested_scenarios"], "missing scenario")
    require(set(payload["changed"]).isdisjoint(payload["affected"]),
            "affected modules include changed modules")
    for suffix in ("", "_fixed"):
        h, t, v, r, a = (entries["art_" + k + suffix] for k in ("history", "source", "verdict", "report", "agent"))
        require(h["run_id"] == t["run_id"], "cross-run trace")
        require(v["input_ids"] == [h["artifact_id"]], "wrong verdict input")
        require(r["input_ids"] == [t["artifact_id"]], "wrong report input")
        require(a["input_ids"] == [t["artifact_id"], r["artifact_id"]], "wrong agent inputs")
        events = {}
        gaps = []
        last_seq = 0
        for event in t["payload"]["events"]:
            seq = event["seq"]
            require(seq > last_seq, "trace sequences must increase")
            if seq > last_seq + 1:
                gaps.append({"from": last_seq + 1, "to": seq - 1})
            events[seq] = event
            last_seq = seq
        require(r["payload"]["gaps"] == gaps, "report gaps do not match trace")
        for finding in r["payload"]["findings"]:
            references = finding["evidence"]
            require(all(ref["source_id"] == t["artifact_id"] and ref["seq"] in events
                        for ref in references), "bad evidence")
            first, second = (events[ref["seq"]] for ref in references)
            require(first["seq"] < second["seq"]
                    and first["event"] == second["event"] == "committed"
                    and first["operation_id"] == second["operation_id"]
                    and first["attempt"] != second["attempt"], "bad duplicate commit evidence")
        effects = sum(op["result"] for op in h["payload"]["operations"])
        require(effects == (1 if suffix else 2), "unexpected effect count")
    return validator


def invoke(cmd, cwd, data):
    raw = subprocess.run(cmd, cwd=cwd, input=json.dumps(data).encode(), stdout=subprocess.PIPE,
                         check=True, timeout=30, env={**os.environ, "MIX_ENV": "test"}).stdout
    return json.loads(raw)


def demo():
    entries = fixtures()
    print("Offline fixture replay   /   no live services or MCP transport", flush=True)
    for suffix, label in [("", "Naive"), ("_fixed", "Idempotent")]:
        history, trace, expected, report = (entries["art_" + k + suffix]
                                             for k in ("history", "source", "verdict", "report"))
        result = invoke(["cargo", "run", "--locked", "--quiet", "-p", "alchemy-contracts"],
                        ROOT, history["payload"])
        observed = invoke(["mix", "run", "--no-compile", "fixture.exs"], ROOT / "elixir", trace)
        require(result == expected["payload"], "unexpected Rust verdict")
        require(observed == report["payload"], "unexpected Elixir report")
        effects = sum(o["result"] for o in history["payload"]["operations"])
        print(f'{label:12} {effects} durable effect(s)   {result["verdict"]:11}   '
              f'{len(observed["findings"])} duplicate finding(s)')
    print("Both payloads match their expected results for each variant.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--validate"]:
        entries = fixtures()
        validate(entries)
        print(f"Validated {len(entries)} artifacts, provenance and fixture expectations.")
    else:
        demo()
