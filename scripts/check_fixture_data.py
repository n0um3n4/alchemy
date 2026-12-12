"""Check the synthetic corpus and the output of two rejected demo inputs."""

import argparse
import json
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path

from demo import FIXTURES, ROOT, SENTINEL, checked_json, fixtures, scan


def verify_scan():
    for path in sorted(FIXTURES.glob("*.json")):
        checked_json(path.read_bytes(), path.name)
    with TemporaryDirectory(prefix="alchemy-sentinel-") as directory:
        log = Path(directory) / "synthetic.log"
        log.write_bytes(b"deliberate negative control: " + SENTINEL)
        try:
            scan(log.read_bytes(), log.name)
        except ValueError:
            print("Fixture scan passed and rejected the marked synthetic log")
            return
    raise ValueError("Secret scanner accepted the marked synthetic log")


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
    args = parser.parse_args()
    try:
        if args.scan:
            verify_scan()
        else:
            verify_redaction()
    except ValueError as error:
        parser.exit(1, f"{error}\n")
