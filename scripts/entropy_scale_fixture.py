"""Generate the synthetic Entropy qualification tree with a known dependency graph."""

import argparse
import hashlib
import os
from pathlib import Path

REVISION = "entropy_scale_v1"
FILE_COUNT = 5_000
TOTAL_BYTES = 50 * 1024**2
MODULES_PER_GROUP = 100
OFFSETS = (1, 2, 7, 13)


def module(number):
    return f"Inventory.Module{number:05d}"


def filename(number):
    group = number * 2 // MODULES_PER_GROUP
    return f"lib/group{group:03d}/modules{number:05d}.ex"


def targets(number):
    group, member = divmod(number, MODULES_PER_GROUP)
    first = group * MODULES_PER_GROUP
    return tuple(first + (member + offset) % MODULES_PER_GROUP for offset in OFFSETS)


def contents(number, changed=False):
    lines = []
    for member in (number * 2, number * 2 + 1):
        lines.extend([f"defmodule {module(member)} do", "  def run(input) do"])
        lines.extend(f"    {module(target)}.normalize(input)" for target in targets(member))
        lines.extend(["    normalize(input)", "  end", ""])
        lines.extend([
            f"  def normalize(input), do: input + {member + int(changed)}",
            "  def select(value) when value > 0, do: value",
            "  def reset(), do: 0",
            "end",
            "",
        ])
    source = "\n".join(lines).encode("ascii")
    size, extra = divmod(TOTAL_BYTES, FILE_COUNT)
    remaining = size + int(number < extra) - len(source)
    comment = b"# Synthetic fixture padding to keep the source byte budget deterministic.\n"
    rows, tail = divmod(remaining, len(comment))
    padding = comment * rows + (b"#" * (tail - 1) + b"\n" if tail else b"")
    return source + padding


def write_tree(root):
    root.mkdir(mode=0o700)
    digest = hashlib.sha256()
    for number in range(FILE_COUNT):
        name = filename(number)
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = contents(number)
        digest.update(name.encode("ascii") + b"\x00" + len(raw).to_bytes(8, "big") + raw)
        with path.open("xb") as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
    return digest.hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="A new directory for the generated tree")
    print(write_tree(parser.parse_args().destination))
