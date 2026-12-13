"""Verify sealed source analysis and the standalone Entropy MCP process."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "probes"))
from check_stdio import (LEGACY, MODERN, PRODUCT_TOOLS, check_tool_failure,
                         initialize_tools, start_probe)


TOOLS = {name: PRODUCT_TOOLS[name] for name in (
    "entropy_index", "entropy_impact", "entropy_explain", "entropy_drift", "entropy_coupling",
)}
ORACLE = ROOT / "servers/entropy/tests/reference-oracle.json"
RUST_CONSUMER = """use crate::dep_a;
use crate::dep_b;
use crate::dep_c;
use crate::dep_d;
use crate::dep_e;

pub fn run() {
    crate::dep_e::run();
    crate::dep_d::run();
    crate::dep_c::run();
    crate::dep_b::run();
    crate::dep_a::run();
    crate::dep_b::backup();
    crate::dep_a::backup();
    crate::dep_d::backup();
    crate::dep_e::backup();
    crate::dep_c::backup();
    crate::dep_a::finish();
    crate::dep_b::finish();
    crate::dep_c::finish();
    crate::dep_d::finish();
    crate::dep_e::finish();
    crate::missing_a::run();
    crate::missing_b::run();
    crate::missing_c::run();
    crate::missing_d::run();
    example_library::one();
    example_library::two();
    example_library::three();
    example_macro!();
    other_example_macro!();
}

mod inner { pub fn skipped() {} }
"""
ELIXIR_WORKER = """defmodule Inventory.Worker do
  alias Inventory.StoreA
  alias Inventory.StoreB
  alias Inventory.StoreC
  alias Inventory.StoreD
  alias Inventory.StoreE

  def run(m) do
    StoreE.run()
    StoreD.run()
    StoreC.run()
    StoreB.run()
    StoreA.run()
    Inventory.StoreB.backup()
    Inventory.StoreA.backup()
    Inventory.StoreD.backup()
    Inventory.StoreE.backup()
    Inventory.StoreC.backup()
    StoreA.finish()
    StoreB.finish()
    StoreC.finish()
    StoreD.finish()
    Elixir.Inventory.StoreE.finish()
    Inventory.MissingA.run()
    Inventory.MissingB.run()
    Inventory.MissingC.run()
    Inventory.MissingD.run()
    m.run()
    m.backup()
    apply(m, :run, [])
    apply(m, :backup, [])
    apply(m, :finish, [])
    apply(m, :other, [])
  end
end
"""


def fixture(tree, reverse=False, changed=False):
    files = {
        "src/consumer.rs": RUST_CONSUMER,
        "lib/inventory/worker.ex": ELIXIR_WORKER,
        "build.rs": 'fn main() { std::fs::write("entropy-executed", "").unwrap(); }\n',
        "mix.exs": '#!/usr/bin/env elixir\nFile.write!("entropy-executed", "")\n',
        "lib/oversize.ex": "#" * 65_537,
    }
    for letter in "abcde":
        files[f"src/dep_{letter}.rs"] = "pub fn run() {}\n"
        revision = 2 if letter == "a" and changed else 1
        files[f"lib/inventory/store_{letter}.ex"] = (
            f"defmodule Inventory.Store{letter.upper()} do\n  def run, do: {revision}\nend\n"
        )
    for name, contents in reversed(files.items()) if reverse else files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf8")
    (tree / "mix.exs").chmod(0o700)
    (tree / "lib/outside.ex").symlink_to(tree.parent / "outside.ex")


def cli(executable, cwd, *args, prefix=()):
    response = subprocess.run([*prefix, executable, *args], cwd=cwd, capture_output=True, timeout=15)
    assert response.returncode == 0 and not response.stderr, response
    return json.loads(response.stdout)


def inspect_snapshot(executable, cwd, state, tree, snapshot, strace):
    trace = cwd / f"{snapshot}.strace"
    coverage = cli(executable, cwd, "snapshot", state, "lab", snapshot, tree,
                   prefix=(strace, "-f", "-e", "trace=%process,%network", "-o", trace))
    syscalls = re.findall(r"^\s*\d+\s+([a-zA-Z0-9_]+)\(", trace.read_text(), re.MULTILINE)
    assert syscalls.count("execve") == 1 and set(syscalls) == {"execve", "exit_group"}, syscalls
    assert not (cwd / "entropy-executed").exists() and not (tree / "entropy-executed").exists()
    assert coverage == {"index_id": snapshot, "coverage": "partial", "exclusions": [
        {"reason": "excluded", "count": 2}, {"reason": "oversize", "count": 1},
        {"reason": "symlink", "count": 1},
    ]}, coverage
    return cli(executable, cwd, "inspect", state, "lab", snapshot)


def check_oracle(snapshot, tree):
    oracle = json.loads(ORACLE.read_text(encoding="utf8"))
    expected_edges = []
    expected_unresolved = []
    for language in oracle.values():
        path = language["source"]
        signature = sha256((tree / path).read_bytes()).hexdigest()
        assert snapshot["sources"][path] == {"module": language["from"], "signature": signature}
        for kind, edges in language["supported"].items():
            for line, target in edges.items():
                expected_edges.append({
                    "from": language["from"], "to": target, "kind": kind, "source_id": signature,
                    "start_line": int(line), "end_line": int(line),
                })
        for reason, lines in language["unresolved"].items():
            expected_unresolved.extend(
                {"source_id": signature, "line": line, "reason": reason} for line in lines
            )
    for actual, expected in ((snapshot["edges"], expected_edges),
                             (snapshot["unresolved"], expected_unresolved)):
        assert sorted(json.dumps(item, sort_keys=True) for item in actual) == sorted(
            json.dumps(item, sort_keys=True) for item in expected
        )
    return len(expected_edges), len(expected_unresolved)


async def call(wire, meta, number, name, arguments, error=None):
    response = await wire.request(number, "tools/call", {**meta, "name": name, "arguments": arguments})
    if error:
        return await check_tool_failure(wire, response, error, "resolve_reference")
    result = response["result"]
    assert result["isError"] is False, result
    value = result["structuredContent"]
    Draft202012Validator(TOOLS[name]["outputSchema"]).validate(value)
    return value


def normalize(events, identities):
    transcript = []
    for event in events:
        if "text" in event:
            frame = event["text"]
            for observed, label in identities.items():
                frame = frame.replace(observed, label)
            transcript.append({"stream": event["stream"], "text": frame})
        else:
            transcript.append(event)
    return transcript


async def exercise(executable, cwd, state, version):
    async with start_probe([executable, "stdio", state, "lab"], cwd) as wire:
        meta = await initialize_tools(wire, version, TOOLS)
        index = await call(wire, meta, 4, "entropy_index", {"snapshot_id": "base"})
        assert index["coverage"] == "partial"
        missing = await call(wire, meta, 5, "entropy_index", {"snapshot_id": "missing"},
                             "unavailable_reference")
        result = await call(wire, meta, 6, "entropy_impact", {"diff_id": "edit"})
        assert result["unresolved_edges"] == 40 and result["suggested_scenarios"] == []
        report = result["report_id"]
        explanation = await call(wire, meta, 7, "entropy_explain",
                                 {"module": "Inventory.Worker", "report_id": report})
        edge, = explanation["path"]
        assert edge["from"] == "Inventory.Worker" and edge["to"] == "Inventory.StoreA"
        body = cli(executable, cwd, "report", state, "lab", report)["payload"]
        assert body["changed"] == ["Inventory.StoreA"] and body["affected"] == ["Inventory.Worker"]
        mapped = await call(wire, meta, 10, "entropy_impact", {"diff_id": "mapped"})
        assert mapped["suggested_scenarios"] == ["worker_crash_after_commit"]
        mapped_id = mapped["report_id"]
        mapped_payload = cli(executable, cwd, "report", state, "lab", mapped_id)["payload"]
        assert mapped_payload["suggested_scenarios"] == mapped["suggested_scenarios"]
        assert mapped["coverage"] == "partial"
        original_reports = sorted((state / "lab").glob("report_*.data"))
        frames = (
            {"id": 8, "method": "tools/call", "params": {
                **meta, "name": "entropy_impact", "arguments": {"diff_id": "edit"},
            }},
            {"method": "notifications/cancelled", "params": {**meta, "requestId": 8}},
        )
        await wire.write(b"".join(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n" for frame in frames))
        assert (await wire.request(9, "tools/list", meta))["result"]["tools"]
        assert await wire.finish() == (b"", b"") and wire.process.returncode == 0
        assert sorted((state / "lab").glob("report_*.data")) == original_reports
    async with start_probe([executable, "stdio", state, "other"], cwd) as other:
        meta = await initialize_tools(other, version, TOOLS)
        forbidden = await call(other, meta, 4, "entropy_explain", {
            "module": "Inventory.Worker", "report_id": report,
        }, "unavailable_reference")
        assert await other.finish() == (b"", b"") and other.process.returncode == 0
    labels = {report: "report_1", mapped_id: "report_mapped",
              missing: "missing_lookup", forbidden: "forbidden_lookup"}
    return {"protocol_version": version, "owner": normalize(wire.events, labels),
            "other": normalize(other.events, labels)}


async def exercise_shared_file(executable, cwd):
    state = cwd / "shared_modules"
    for name, value in (("shared_base", 1), ("shared_head", 2)):
        tree = cwd / name
        tree.mkdir()
        (tree / "pair.ex").write_text(
            "defmodule Inventory.First do\n"
            "  alias Inventory.Second\n"
            "  def read, do: Second.read()\n"
            "end\n"
            "defmodule Inventory.Second do\n"
            f"  def read, do: {value}\n"
            "end\n",
            encoding="utf8",
        )
        (tree / "consumer.ex").write_text(
            "defmodule Inventory.Consumer do\n"
            "  def read, do: Inventory.Second.read()\n"
            "end\n",
            encoding="utf8",
        )
        cli(executable, cwd, "snapshot", state, "lab", name, tree)
    imported = cli(executable, cwd, "inspect", state, "lab", "shared_base")
    source = imported["sources"]["pair.ex"]
    assert (source["module"], source["additional_modules"]) == ("Inventory.First", ["Inventory.Second"])
    assert {edge["from"] for edge in imported["edges"]} == {"Inventory.First", "Inventory.Consumer"}
    assert {edge["to"] for edge in imported["edges"]} == {"Inventory.Second"}
    cli(executable, cwd, "diff", state, "lab", "shared_edit", "shared_base", "shared_head")
    async with start_probe([executable, "stdio", state, "lab"], cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        result = await call(wire, meta, 4, "entropy_impact", {"diff_id": "shared_edit"})
        payload = cli(executable, cwd, "report", state, "lab", result["report_id"])["payload"]
        assert payload["changed"] == ["Inventory.First", "Inventory.Second"]
        assert payload["affected"] == ["Inventory.Consumer"] and payload["coverage"] == "complete"
        assert await wire.finish() == (b"", b"")


async def main(executable, strace, output):
    with TemporaryDirectory(prefix="alchemy-entropy-") as directory:
        cwd = Path(directory)
        state = cwd / "state"
        (cwd / "outside.ex").write_text("defmodule Outside do\nend\n", encoding="utf8")
        base, reversed_base, head = (cwd / name for name in ("base", "reversed", "head"))
        fixture(base)
        fixture(reversed_base, reverse=True)
        fixture(head, changed=True)
        first = inspect_snapshot(executable, cwd, state, base, "base", strace)
        reverse = inspect_snapshot(executable, cwd, state, reversed_base, "reversed", strace)
        after = inspect_snapshot(executable, cwd, state, head, "head", strace)
        supported, unresolved = check_oracle(first, base)
        assert (supported, unresolved) == check_oracle(after, head) == (40, 20)
        del first["index_id"], reverse["index_id"]
        assert json.dumps(first) == json.dumps(reverse)
        (head / "lib/inventory/store_a.ex").unlink()
        cli(executable, cwd, "diff", state, "lab", "edit", "base", "head")
        cli(executable, cwd, "diff", state, "lab", "mapped", "base", "head", "inventory_scenarios_v1")
        denied = subprocess.run([executable, "diff", state, "lab", "denied", "base", "head", "unknown"],
                                cwd=cwd, capture_output=True, timeout=10)
        assert denied.returncode == 1 and not (state / "lab/diff_denied.data").exists()
        cases = [await exercise(executable, cwd, state, version) for version in (MODERN, LEGACY)]
        await exercise_shared_file(executable, cwd)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        evidence = {"supported": supported, "unresolved": unresolved, "traced_imports": 3, "cases": cases}
        output.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Entropy: 40 verified references, 20 unresolved, three isolated imports and both MCP revisions passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, default=ROOT / "target/release/entropy")
    parser.add_argument("--strace", default="strace")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    asyncio.run(main(args.executable.resolve(), args.strace, args.output))
