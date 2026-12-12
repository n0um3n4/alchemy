"""Verify Entropy's pinned Rust and Elixir function decision counts."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_entropy import LEGACY, MODERN, ROOT, TOOLS, call, cli, initialize_tools, start_probe


RUST = """pub fn decision(a: bool, b: bool, n: i32) -> i32 {
    fn nested(x: bool) -> i32 { if x { 1 } else { 0 } }
    if a && b {
        match n {
            1 if a || b => nested(a),
            _ => 0,
        }
    } else {
        0
    }
}
"""
ELIXIR = """defmodule Inventory.Branching do
  def decision(a, b) when is_boolean(a) and is_boolean(b) do
    if a or b do
      case a do
        true when b -> 1
        _ -> 0
      end
    else
      fn x -> if x, do: 1, else: 0 end
    end
  end
  def variant(0), do: 0
  def variant(n) when n > 0, do: 1
end
"""
EXPECTED = {
    "crate.logic::decision/3": (7, 6),
    "crate.logic::decision/3::nested/1": (2, 3),
    "Inventory.Branching.decision/2": (8, 7),
    "Inventory.Branching.variant/1": (None, 1),
}


def write_tree(base, changed):
    (base / "src").mkdir(parents=True)
    rust = RUST.replace("if a && b", "if a").replace("if x", "if x && true") if changed else RUST
    (base / "src/logic.rs").write_text(rust, encoding="utf8")
    elixir = ELIXIR.replace("if a or b", "if a").replace("  def variant(n) when n > 0, do: 1\n", "") if changed else ELIXIR
    (base / "branching.ex").write_text(elixir, encoding="utf8")


async def main():
    executable = ROOT / "target/release/entropy"
    with TemporaryDirectory(prefix="alchemy-entropy-branches-") as directory:
        cwd = Path(directory).resolve()
        state = cwd / "state"
        functions = []
        for index, revision in enumerate(("base", "head")):
            tree = cwd / revision
            write_tree(tree, changed=index == 1)
            cli(executable, cwd, "snapshot", state, "lab", revision, tree)
            snapshot = cli(executable, cwd, "inspect", state, "lab", revision)
            actual = snapshot["functions"]
            assert {entry["name"]: entry["branches"] for entry in actual.values()} == {
                name: expected[index] for name, expected in EXPECTED.items()
            }, actual
            functions.append({entry["name"]: identifier for identifier, entry in actual.items()})
        assert functions[0] == functions[1]
        cli(executable, cwd, "diff", state, "lab", "changed", "base", "head")
        expected = sorted(
            ({"function_id": functions[0][name], "base": before, "head": after}
             for name, (before, after) in EXPECTED.items() if before is not None and after is not None),
            key=lambda item: item["function_id"],
        )
        for version in (MODERN, LEGACY):
            async with start_probe([executable, "stdio", state, "lab"], cwd) as wire:
                meta = await initialize_tools(wire, version, TOOLS)
                report = await call(wire, meta, 4, "entropy_drift", {
                    "diff_id": "changed", "policy_id": "inventory_layers_v1",
                })
                assert report["branch_deltas"] == expected
                assert await wire.finish() == (b"", b"")
    path = Path("dist/ent-2-branching.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"counts": EXPECTED, "function_ids": functions[0], "deltas": expected},
                               indent=2) + "\n", encoding="utf8")
    print("Entropy branching: guards, arms, nested functions and short-circuit decisions passed")


if __name__ == "__main__":
    asyncio.run(main())
