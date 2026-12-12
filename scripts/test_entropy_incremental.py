"""Compare cold and incremental Entropy indexes over disposable source history."""

from hashlib import sha256
import json
import os
from pathlib import Path
import select
import subprocess
import sys
from tempfile import TemporaryDirectory

from test_entropy import ROOT, cli


EXE = ROOT / "target/release/entropy"
GIT = [
    "git", "-c", "user.name=Entropy Fixture", "-c", "user.email=fixture@invalid",
    "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
]


def git(tree, *args):
    env = {**os.environ, "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
           "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}
    result = subprocess.run([*GIT, "-C", tree, *args], env=env, capture_output=True, check=True, timeout=10)
    return result.stdout.decode().strip()


def revision(tree, number):
    if number == 0:
        (tree / "src").mkdir()
        (tree / "src/util.rs").write_text("pub fn run() {}\n", encoding="utf8")
        for name in "AB":
            (tree / f"store_{name.lower()}.ex").write_text(
                f"defmodule Inventory.Store{name} do\n  def run, do: 2\nend\n", encoding="utf8",
            )
    if number == 50:
        (tree / "store_b.ex").unlink()

    target = "A" if number < 25 else "B"
    (tree / "worker.ex").write_text(
        f"defmodule Inventory.Worker do\n  alias Inventory.Store{target}\n"
        f"  def run, do: Store{target}.run()\nend\n", encoding="utf8",
    )
    (tree / "src/count.rs").write_text(
        f"pub fn run() -> usize {{ crate::util::run(); {number} }}\n", encoding="utf8",
    )
    git(tree, "add", "--all")
    git(tree, "commit", "--quiet", "-m", f"test(entropy): synthesize revision {number}")
    return git(tree, "rev-parse", "HEAD")


def inspect(cwd, state, identifier):
    data = cli(EXE, cwd, "inspect", state, "lab", identifier)
    data.pop("index_id")
    assert "parsed_sources" not in data
    return data


def clone_snapshot(state, source, target, downgrade=False):
    data = (state / f"lab/snapshot_{source}.data").read_bytes().split(b"\n", 1)[1]
    parsed = json.loads(data)
    parsed["index_id"] = target
    if downgrade:
        parsed["extractor_revision"] = "entropy_static_v1"
    payload = json.dumps(parsed, sort_keys=True, separators=(",", ":")).encode()
    seal = sha256(payload).hexdigest().encode()
    (state / f"lab/snapshot_{target}.data").write_bytes(seal + b"\n" + payload)


def fail(cwd, *args):
    result = subprocess.run([EXE, *args], cwd=cwd, capture_output=True, timeout=10)
    assert result.returncode == 1 and result.stdout == b"", result


def interrupted_generation(cwd, state, tree, stage, previous, mapping):
    writer = """
import fcntl
from pathlib import Path
import sys
stage = Path(sys.argv[1])
with stage.with_name(".publish.lock").open("rb") as owner:
    fcntl.flock(owner, fcntl.LOCK_EX)
    stage.write_bytes(b"partial sealed snapshot")
    print("staged", flush=True)
    sys.stdin.read()
"""
    with subprocess.Popen([sys.executable, "-c", writer, stage], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, cwd=cwd) as process:
        try:
            assert select.select([process.stdout], [], [], 5)[0]
            assert process.stdout.readline() == b"staged\n"
            fail(cwd, "inspect", state, "lab", "incremental_80")
            fail(cwd, "update-snapshot", state, "lab", "incremental_80", tree, previous, mapping)
            assert stage.read_bytes() == b"partial sealed snapshot"
        finally:
            process.kill()
            process.wait(timeout=5)


def main():
    measurements = []
    with TemporaryDirectory(prefix="alchemy-entropy-generations-") as directory:
        cwd = Path(directory)
        tree = cwd / "tree"
        tree.mkdir()
        git(tree, "init", "--quiet", "--template=")
        state = cwd / "state"
        stage = state / "lab/.publishing"
        for n in range(100):
            commit = revision(tree, n)
            previous = f"incremental_{n - 1}"
            mapping = "inventory_v1" if n < 70 else "inventory_v2"
            cold = f"cold_{n}"
            incremental = f"incremental_{n}"
            if n == 0:
                cli(EXE, cwd, "snapshot", state, "lab", incremental, tree, mapping)
                reused = 0
            else:
                if n == 60:
                    clone_snapshot(state, previous, "old_parser", downgrade=True)
                    assert inspect(cwd, state, "old_parser")["extractor_revision"] == "entropy_static_v1"
                    previous = "old_parser"
                if n == 80:
                    interrupted_generation(cwd, state, tree, stage, previous, mapping)
                result = cli(EXE, cwd, "update-snapshot", state, "lab", incremental, tree, previous, mapping)
                reused = result["reused_files"]
                expected = 0 if n in (60, 70) else 4 if n < 50 and n != 25 else 3
                assert reused == expected, (n, result)
                assert not stage.exists()
            cli(EXE, cwd, "snapshot", state, "lab", cold, tree, mapping)
            full = inspect(cwd, state, cold)
            assert inspect(cwd, state, incremental) == full, (n, commit)
            targets = {edge["to"] for edge in full["edges"] if edge["from"] == "Inventory.Worker"}
            expected_targets = {"Inventory.StoreA"} if n < 25 else {"Inventory.StoreB"} if n < 50 else set()
            assert targets == expected_targets, (n, targets, full["unresolved"])
            measurements.append({
                "revision": n, "commit": commit, "reused_files": reused,
                "normalized_sha256": sha256(json.dumps(full, sort_keys=True).encode()).hexdigest(),
            })

        old = state / "lab/snapshot_incremental_99.data"
        os.link(old, stage)
        published = old.read_bytes()
        fail(cwd, "update-snapshot", state, "lab", "incremental_99", tree, "incremental_98", mapping)
        assert old.read_bytes() == published and not stage.exists()
        old.write_bytes(b"invalid seal\n" + published.split(b"\n", 1)[1])
        fail(cwd, "update-snapshot", state, "lab", "unverified", tree, "incremental_99", mapping)
        assert not (state / "lab/snapshot_unverified.data").exists()
    output = Path("dist/ent-2-incremental.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        "commit_count": 100, "mismatches": 0, "interrupted_generation_recovered": True,
        "revisions": measurements,
    }, indent=2) + "\n", encoding="utf8")
    print("Entropy: all 100 incremental generations matched cold indexing")


if __name__ == "__main__":
    main()
