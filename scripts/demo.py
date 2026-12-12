"""Verify the synthetic example. Run each language against its own evidence."""
from pathlib import Path
import json
import os
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples" / "duplication"
SENTINEL = b"alchemy_m0_3_dummy_secret"
SECRET_SHAPES = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    rb"|\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{82})\b"
    rb"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def scan(data, label):
    require(SENTINEL not in data and not SECRET_SHAPES.search(data), f"Secret-shaped value in {label}")


def checked_json(data, label):
    def unique_fields(pairs):
        fields = dict(pairs)
        require(len(fields) == len(pairs), f"Duplicate JSON field in {label}")
        return fields

    scan(data, label)
    try:
        value = json.loads(data.decode("utf8"), object_pairs_hook=unique_fields)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError(f"Invalid JSON in {label}") from None
    scan(json.dumps(value).encode("utf8"), label)
    return value


def fixtures():
    entries = {}
    for path in sorted(FIXTURES.glob("*.json")):
        obj = checked_json(path.read_bytes(), path.name)
        require(isinstance(obj, dict), f"Expected an artifact object in {path.name}")
        require(path.stem == obj.get("artifact_id"), f"wrong artifact name in {path.name}")
        entries[path.stem] = obj
    return entries


def validate(entries):
    from jsonschema import Draft202012Validator
    schema = json.loads((ROOT / "contracts/v1/duplication.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for key, entry in entries.items():
        require(validator.is_valid(entry), f"schema violation in {key}")
        require(all(i in entries for i in entry.get("input_ids", [])), f"missing parent of {key}")
    require(entries["art_impact"]["input_ids"] == ["diff-1"], "incorrect diff")
    require("worker_crash_after_commit" in entries["art_impact"]["payload"]["suggested_scenarios"], "missing scenario")
    for suffix in ("", "_fixed"):
        h, t, v, r, a = (entries["art_" + k + suffix] for k in ("history", "source", "verdict", "report", "agent"))
        require(h["run_id"] == t["run_id"], "cross-run trace")
        require(v["input_ids"] == [h["artifact_id"]], "wrong verdict input")
        require(r["input_ids"] == [t["artifact_id"]], "wrong report input")
        require(a["input_ids"] == [t["artifact_id"], r["artifact_id"]], "wrong agent inputs")
        require(a["payload"]["output_id"] == r["artifact_id"], "wrong agent output")
        events = {event["seq"]: event for event in t["payload"]["events"]}
        require(len(events) == len(t["payload"]["events"]), "duplicate trace sequence")
        for finding in r["payload"]["findings"]:
            references = finding["evidence"]
            require(all(ref["source_id"] == t["artifact_id"] and ref["seq"] in events
                        for ref in references), "bad evidence")
            first, second = (events[ref["seq"]] for ref in references)
            require(first["event"] == second["event"] == "committed"
                    and first["operation_id"] == second["operation_id"]
                    and first["attempt"] != second["attempt"], "bad duplicate commit evidence")
        effects = sum(op["result"] for op in h["payload"]["operations"])
        require(effects == (1 if suffix else 2), "unexpected effect count")
    return validator


def invoke(cmd, cwd, data):
    result = subprocess.run(cmd, cwd=cwd, input=json.dumps(data).encode(), capture_output=True,
                            timeout=30, env={**os.environ, "MIX_ENV": "test"})
    tool = cmd[0]
    scan(result.stderr, f"{tool} stderr")
    require(result.returncode == 0, f"{tool} demo failed with exit {result.returncode}")
    return checked_json(result.stdout, f"{tool} stdout")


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
    try:
        if sys.argv[1:] == ["--validate"]:
            entries = fixtures()
            validate(entries)
            print(f"Validated {len(entries)} artifacts, provenance and fixture expectations.")
        else:
            demo()
    except ValueError as error:
        sys.exit(str(error))
