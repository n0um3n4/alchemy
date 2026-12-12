"""Interrupt the actual Blackbox importer at parsing, indexing and publication boundaries."""

import asyncio
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from test_blackbox import ROOT, run, start_probe
from test_blackbox_replay import trace


PROJECT = ROOT / "elixir/blackbox"


def count(state, scope, source):
    database = state / "blackbox.sqlite"
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT COUNT(*) FROM records WHERE workspace = ? AND id = ?",
                            (scope, source)).fetchone()[0]


async def check(cwd, state, phase):
    scope = f"stop_{phase}"
    stable = cwd / "stable.json"
    stable.write_text(json.dumps(trace("stable")), encoding="utf8")
    run(cwd, "import-trace", state, scope, stable)
    old = run(cwd, "trace-manifest", state, scope, "stable")

    source = cwd / "incoming.json"
    encoded = json.dumps(trace("incoming")).encode()
    source.write_bytes(encoded)
    expected_digest = sha256(encoded).hexdigest()
    visible = phase == "published"
    command = ["mix", "run", "--no-compile", "--no-deps-check", "--no-start",
               "test/import_boundary.exs", state, scope, source, phase]
    env = {**os.environ, "LC_ALL": "C", "MIX_ENV": "test",
           "ERL_FLAGS": "+S 2:2 +SDcpu 1 +SDio 1 +A 2"}
    async with start_probe(command, PROJECT, env=env) as interrupted:
        async with asyncio.timeout(8):
            checkpoint = b"\n"
            while checkpoint and not checkpoint.strip():
                checkpoint = await interrupted.process.stdout.readline()
        if not checkpoint:
            failure = await asyncio.wait_for(interrupted.process.stderr.read(2048), 2)
            raise AssertionError((phase, failure.decode(errors="replace")))
        assert checkpoint == f"{phase}\n".encode(), (phase, checkpoint)
        assert count(state, scope, "incoming") == int(visible)
        if visible:
            manifest = run(cwd, "trace-manifest", state, scope, "incoming")
            assert manifest["source_sha256"] == expected_digest and manifest["record_count"] == 9
        else:
            run(cwd, "trace-findings", state, scope, "incoming", error="unavailable_reference")
        interrupted.process.kill()
        await interrupted.process.wait()

    assert count(state, scope, "incoming") == int(visible)
    assert run(cwd, "import-trace", state, scope, source) == {"source_id": "incoming"}
    assert run(cwd, "import-trace", state, scope, source) == {"source_id": "incoming"}
    assert count(state, scope, "incoming") == 1
    manifest = run(cwd, "trace-manifest", state, scope, "incoming")
    assert manifest["source_sha256"] == expected_digest and manifest["record_count"] == 9
    assert len(run(cwd, "trace-findings", state, scope, "incoming")["findings"]) == 2
    source.write_bytes(encoded + b"\n")
    run(cwd, "import-trace", state, scope, source, error="conflict")
    assert run(cwd, "trace-manifest", state, scope, "stable") == old
    assert sorted(path.name for path in state.iterdir()) == ["blackbox.sqlite"]
    return {"phase": phase, "visible_at_interruption": visible, "retained_rows_after_retry": 1,
            "source_sha256": expected_digest}


async def main():
    with TemporaryDirectory(prefix="alchemy-blackbox-recovery-") as directory:
        cwd = Path(directory).resolve()
        state = cwd / "state"
        state.mkdir(mode=0o700)
        cases = [await check(cwd, state, phase)
                 for phase in ("parsing", "indexing", "publishing", "published")]
    path = Path("dist/bbx-2-recovery.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cases": cases}, indent=2) + "\n", encoding="utf8")
    print("Blackbox: interrupted imports recovered one complete snapshot with no staging files")


if __name__ == "__main__":
    asyncio.run(main())
