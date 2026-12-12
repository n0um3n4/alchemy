"""Verify first-parent co-change counts against a hand-calculated history."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from test_entropy import LEGACY, MODERN, TOOLS, call, cli, initialize_tools, start_probe


def touch(module):
    return {"kind": "touch", "module": module}


def history():
    a, b = touch("Inventory.A"), touch("Inventory.B")
    rows = [
        [a, b], [a, b], [a, b],
        [{"kind": "rename", "from": "Inventory.A", "to": "Inventory.New"}, a],
        [a], [a], [b], [a, b], [a, b, *(touch(f"Reformat.Module_{i}") for i in range(51))],
    ]
    commits = [
        {"revision": f"rev_{index}", "parents": [f"rev_{index - 1}" if index else "omitted_parent"],
         "changes": changes}
        for index, changes in enumerate(rows)
    ]
    commits[7]["parents"].append("merged_branch")
    return {"schema_version": 1, "shallow": True, "commits": commits}


async def exercise(executable, cwd, state, version):
    async with start_probe([executable, "stdio", state, "lab"], cwd) as wire:
        meta = await initialize_tools(wire, version, TOOLS)
        args = {"history_id": "history", "module": "Inventory.A"}
        result = await call(wire, meta, 4, "entropy_coupling", args)
        assert result == {
            "module": "Inventory.A", "shallow": True, "touches": 6, "truncated": False,
            "window": {"first_revision": "rev_0", "last_revision": "rev_8", "eligible_commits": 7},
            "exclusions": [{"reason": "merge", "count": 1}, {"reason": "bulk_change", "count": 1}],
            "ranking": [{"module": "Inventory.B", "touches": 4, "joint_touches": 3, "union_touches": 7}],
        }, result
        renamed = await call(wire, meta, 5, "entropy_coupling", {**args, "module": "Inventory.New"})
        assert renamed["touches"] == 1 and renamed["ranking"] == []
        untouched = await call(wire, meta, 6, "entropy_coupling", {**args, "module": "Never.Observed"})
        assert untouched["touches"] == 0 and untouched["ranking"] == []
        await call(wire, meta, 7, "entropy_coupling", {**args, "history_id": "invalid"},
                   error="unavailable_reference")
        assert await wire.finish() == (b"", b"") and wire.process.returncode == 0
    return {"protocol": version, "report": result, "renamed": renamed, "untouched": untouched}


async def main():
    metadata = json.loads(subprocess.check_output(["cargo", "metadata", "--locked", "--no-deps", "--format-version", "1"]))
    executable = Path(metadata["target_directory"]) / "release/entropy"
    with TemporaryDirectory(prefix="alchemy-entropy-coupling-") as directory:
        cwd = Path(directory).resolve()
        state = cwd / "state"
        file = cwd / "history.json"
        source = history()
        file.write_text(json.dumps(source), encoding="utf8")
        assert cli(executable, cwd, "history", state, "lab", "history", file) == {"history_id": "history"}
        invalid = deepcopy(source)
        invalid["commits"][2]["parents"] = ["not_first_parent"]
        file.write_text(json.dumps(invalid), encoding="utf8")
        rejected = subprocess.run([executable, "history", state, "lab", "invalid", file],
                                  cwd=cwd, capture_output=True, timeout=5)
        assert rejected.returncode == 1 and not rejected.stdout
        assert json.loads(rejected.stderr)["code"] == "invalid_input"
        results = [await exercise(executable, cwd, state, version) for version in (MODERN, LEGACY)]
    path = Path("dist/ent-2-coupling.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"results": results}, indent=2) + "\n", encoding="utf8")
    print("Entropy coupling: 3/7, first-parent exclusions, rename and zero-touches controls passed")


if __name__ == "__main__":
    asyncio.run(main())
