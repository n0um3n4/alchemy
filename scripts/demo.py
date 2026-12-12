"""Verify the synthetic example. Run each language against its own evidence."""
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import tomllib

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


def read_corpus(directory=FIXTURES):
    directory = directory.absolute()
    require(directory.is_dir() and directory.resolve() == directory, "Expected a local fixture directory")
    manifest = directory / "origins.toml"
    require(not manifest.is_symlink() and manifest.is_file(), "Missing local fixture origins")
    origin_data = manifest.read_bytes()
    scan(origin_data, manifest.name)
    try:
        groups = tomllib.loads(origin_data.decode("utf8")).get("source")
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise ValueError("Invalid fixture origins") from None
    require(isinstance(groups, list) and groups, "Expected at least one fixture origin group")

    origins = {}
    for group in groups:
        require(isinstance(group, dict), "Invalid fixture origin group")
        origin, names = group.get("origin"), group.get("files")
        require(isinstance(origin, str) and origin.strip(), "Expected a fixture origin description")
        require(isinstance(names, list) and names, "Expected fixture files for each origin")
        scan(origin.encode("utf8"), "fixture origin")
        for name in names:
            require(
                isinstance(name, str) and Path(name).name == name and Path(name).suffix == ".json",
                "Expected a local JSON fixture name",
            )
            require(name not in origins, "Fixture has more than one origin")
            origins[name] = origin
    require(origins.keys() == {path.name for path in directory.glob("*.json")},
            "Fixture origins must account for every JSON artifact in the corpus")

    entries = {}
    inventory = []
    for name, origin in sorted(origins.items()):
        path = directory / name
        require(not path.is_symlink() and path.is_file(), f"Expected a regular fixture file for {name}")
        data = path.read_bytes()
        obj = checked_json(data, name)
        require(isinstance(obj, dict), f"Expected an artifact object in {name}")
        require(path.stem == obj.get("artifact_id"), f"wrong artifact name in {name}")
        entries[path.stem] = obj
        inventory.append({"file": name, "origin": origin, "sha256": sha256(data).hexdigest()})
    return entries, inventory


def fixtures():
    entries, _ = read_corpus()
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
