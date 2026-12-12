"""Check the synthetic corpus and the output of two rejected demo inputs."""

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from demo import FIXTURES, ROOT, SENTINEL, checked_json, fixtures, read_corpus, scan, validate


def verify_scan():
    entries, inventory = read_corpus()
    validate(entries)
    print(f"Validated {len(entries)} artifacts, provenance and fixture expectations.")
    escaped = f"\\u{SENTINEL[0]:04x}".encode("ascii") + SENTINEL[1:]
    controls = (
        ("synthetic.log", b"deliberate negative control: " + SENTINEL, scan),
        ("synthetic-snapshot.json", b'{"message": "' + escaped + b'"}', checked_json),
    )
    negative_controls = {}
    with TemporaryDirectory(prefix="alchemy-sentinel-") as directory:
        for name, data, check in controls:
            path = Path(directory) / name
            path.write_bytes(data)
            try:
                check(path.read_bytes(), name)
            except ValueError as error:
                if str(error) != f"Secret-shaped value in {name}":
                    raise
                negative_controls[name] = "rejected"
            else:
                raise ValueError(f"Secret scanner accepted the marked {name}")
    print("Fixture scan passed and rejected the marked synthetic log and JSON snapshot")
    return {
        "inventory_version": 1,
        "directory": FIXTURES.relative_to(ROOT).as_posix(),
        "artifacts": inventory,
        "negative_controls": negative_controls,
    }


def write_inventory(path, inventory):
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / path.name
        staged.write_text(json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf8")
        staged.replace(path)


def verify_redaction():
    artifact = fixtures()
    history = artifact["art_history"]["payload"]
    trace = artifact["art_source"]
    controls = (
        (["cargo", "run", "--locked", "--quiet", "-p", "alchemy-contracts"], ROOT,
         history, history["operations"][0], b"invalid_history\n"),
        (["mix", "run", "--no-compile", "fixture.exs"], ROOT / "elixir",
         trace, trace["payload"]["events"][0], b"invalid_trace\n"),
    )
    for command, cwd, payload, row, diagnostic in controls:
        row["body"] = SENTINEL.decode("ascii")
        result = subprocess.run(command, cwd=cwd, input=json.dumps(payload).encode(),
                                capture_output=True, timeout=30)
        scan(result.stdout, f"{command[0]} stdout")
        scan(result.stderr, f"{command[0]} stderr")
        if result.returncode != 1 or result.stdout or result.stderr != diagnostic:
            raise ValueError(f"Unexpected rejected-input result from {command[0]}")
    print("Rust and Elixir rejected synthetic free text with redacted diagnostics")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scan", action="store_true")
    mode.add_argument("--redaction", action="store_true")
    parser.add_argument("--report", type=Path, help="Write the fixture inventory after a successful scan")
    args = parser.parse_args()
    if args.report is not None and not args.scan:
        parser.error("--report requires --scan")
    try:
        if args.scan:
            inventory = verify_scan()
            if args.report is not None:
                write_inventory(args.report, inventory)
                print(f"Wrote the synthetic corpus inventory to {args.report}.")
        else:
            verify_redaction()
    except ValueError as error:
        parser.exit(1, f"{error}\n")
