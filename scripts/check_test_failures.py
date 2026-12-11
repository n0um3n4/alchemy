"""Verify that each language's failing test makes the actual CI target fail."""

from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
CONTROLS = (
    (
        "crates/alchemy-contracts/tests/m0_1_failure_control.rs",
        '#[test]\nfn m0_1_rust_failure_control() {\n    panic!("m0_1_rust_failure");\n}\n',
        b"m0_1_rust_failure\n",
    ),
    (
        "elixir/test/m0_1_failure_control_test.exs",
        'defmodule Alchemy.M01FailureControlTest do\n'
        '  use ExUnit.Case\n\n'
        '  test "M0.1 failure control" do\n'
        '    flunk("m0_1_exunit_failure")\n'
        '  end\n'
        'end\n',
        b"m0_1_exunit_failure\n",
    ),
)


def verify_failure(relative_path, source, marker):
    path = ROOT / relative_path
    path.parent.mkdir(exist_ok=True)
    control = path.open("x", encoding="utf-8")
    try:
        with control:
            control.write(source)
        result = subprocess.run(
            ["make", "ci"], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
    finally:
        path.unlink()
    if result.returncode == 0 or marker not in result.stdout:
        print(result.stdout.decode(errors="replace"))
        raise SystemExit(f"Expected test failure was not observed in {relative_path}")
    print(f"{relative_path}: expected test failure stopped make ci (exit {result.returncode})")


if __name__ == "__main__":
    for control in CONTROLS:
        verify_failure(*control)
