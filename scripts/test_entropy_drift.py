"""Check Entropy's architecture drift reports against synthetic base and head trees."""

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from test_entropy import (LEGACY, MODERN, TOOLS, call, check_tool_failure,
                          cli, initialize_tools, start_probe)


def tree(destination, head):
    relations = {
        "Inventory.Domain.Legacy": ["Inventory.Storage.Core"],
        "Inventory.Storage.Core": [],
        "Split.A": ["Split.B"], "Split.B": ["Split.A"],
        "Split.C": ["Split.D"], "Split.D": ["Split.C"],
        "Expand.A": ["Expand.B"], "Expand.B": ["Expand.A"], "Expand.C": [],
    }
    if head:
        relations["Inventory.Domain.Added"] = ["Inventory.Storage.Core"]
        relations["Expand.B"].append("Expand.C")
        relations["Expand.C"].append("Expand.A")
    else:
        relations["Inventory.Domain.Deleted"] = ["Inventory.Storage.Core"]
        relations["Split.B"].append("Split.C")
        relations["Split.D"].append("Split.A")

    sources = {}
    destination.mkdir()
    for module, dependencies in relations.items():
        if dependencies:
            calls = "".join(f"    {target}.work()\n" for target in dependencies)
            content = f"defmodule {module} do\n  def work do\n{calls}  end\nend\n"
        else:
            content = f"defmodule {module} do\n  def work, do: :ok\nend\n"
        if head and module == "Inventory.Domain.Legacy":
            content = "\n" + content
        data = content.encode()
        (destination / f"{module}.ex").write_bytes(data)
        sources[module] = data
    return sources


def verify_witnesses(cycles, snapshot):
    ends = set()
    for cycle in cycles:
        path = cycle["edges"]
        assert path[0]["from"] == path[-1]["to"]
        assert all(left["to"] == right["from"] for left, right in zip(path, path[1:]))
        assert all(edge in snapshot["edges"] for edge in path)
        ends.add(path[0]["from"])
    return ends


def previous_snapshot(state, source):
    # Write the previous persisted shape into this isolated registry.
    legacy = dict(source, index_id="legacy")
    legacy.pop("extractor_revision")
    payload = json.dumps(legacy).encode()
    (state / "lab" / "snapshot_legacy.data").write_bytes(
        sha256(payload).hexdigest().encode() + b"\n" + payload,
    )


async def exercise(executable, cwd, state, sources, snapshots, version):
    async with start_probe([executable, "stdio", state, "lab"], cwd) as wire:
        meta = await initialize_tools(wire, version, TOOLS)
        args = {"diff_id": "change", "policy_id": "inventory_layers_v1"}
        report = await call(wire, meta, 4, "entropy_drift", args)
        assert report["truncated"] is False and report["branch_deltas"] == []
        assert verify_witnesses(report["added_cycles"], snapshots[1]) == {"Split.A", "Split.C", "Expand.C"}
        assert verify_witnesses(report["removed_cycles"], snapshots[0]) == {"Split.A", "Expand.A"}
        for key, suffix, index in (("added_violations", "Added", 1), ("removed_violations", "Deleted", 0)):
            module = f"Inventory.Domain.{suffix}"
            [violation] = report[key]
            assert violation["from"] == module and violation["to"] == "Inventory.Storage.Core"
            assert violation["rule_id"] == "domain_cannot_depend_on_storage"
            data = sources[index][module]
            assert violation["source_id"] == sha256(data).hexdigest()
            line = data.decode().splitlines()[violation["start_line"] - 1]
            assert line.strip() == "Inventory.Storage.Core.work()" and violation["start_line"] == violation["end_line"]
            assert {field: value for field, value in violation.items() if field != "rule_id"} in snapshots[index]["edges"]
        await call(wire, meta, 5, "entropy_drift", {**args, "policy_id": "unregistered"},
                   error="unavailable_reference")
        incompatible = await wire.request(6, "tools/call", {
            **meta, "name": "entropy_drift", "arguments": {**args, "diff_id": "incompatible"},
        })
        await check_tool_failure(wire, incompatible, "unsupported_schema", "correct_request")
        still_readable = await call(wire, meta, 7, "entropy_index", {"snapshot_id": "legacy"})
        assert still_readable["index_id"] == "legacy"
        assert await wire.finish() == (b"", b"") and wire.process.returncode == 0
    return {"protocol": version, "report": report, "wire": wire.events}


async def main():
    metadata = json.loads(subprocess.check_output(["cargo", "metadata", "--locked", "--no-deps", "--format-version", "1"]))
    executable = Path(metadata["target_directory"]) / "release/entropy"
    with TemporaryDirectory(prefix="alchemy-entropy-drift-") as directory:
        cwd = Path(directory).resolve()
        state = cwd / "state"
        sources = [tree(cwd / revision, revision == "head") for revision in ("base", "head")]
        for revision in ("base", "head"):
            cli(executable, cwd, "snapshot", state, "lab", revision, cwd / revision)
        snapshots = [cli(executable, cwd, "inspect", state, "lab", revision) for revision in ("base", "head")]
        cli(executable, cwd, "diff", state, "lab", "change", "base", "head")
        previous_snapshot(state, snapshots[0])
        cli(executable, cwd, "diff", state, "lab", "incompatible", "legacy", "head")
        results = [await exercise(executable, cwd, state, sources, snapshots, version) for version in (MODERN, LEGACY)]
    assert results[0]["report"] == results[1]["report"]
    path = Path("dist/ent-2-drift.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"results": results}, indent=2) + "\n", encoding="utf8")
    print("Entropy drift: inherited, new, and removed violations, split and expanded cycles, and baseline checks passed")


if __name__ == "__main__":
    asyncio.run(main())
