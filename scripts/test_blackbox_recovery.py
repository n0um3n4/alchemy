"""Interrupt the actual Blackbox importer at parsing, indexing and publication boundaries."""

import asyncio
from contextlib import closing, suppress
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


async def check(cwd, state, phase, beam_paths):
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
    command = ["elixir", *beam_paths, PROJECT / "test/import_boundary.exs", state, scope, source, phase]
    env = {"PATH": os.environ["PATH"], "LC_ALL": "C.UTF-8",
           "ERL_FLAGS": "-no_dot_erlang +fnu +S 2:2 +SDcpu 1 +SDio 1 +A 2"}
    async with start_probe(command, cwd, env=env) as interrupted:
        async with asyncio.timeout(8):
            checkpoint = b"\n"
            while checkpoint and not checkpoint.strip():
                checkpoint = await interrupted.process.stdout.readline()
        if checkpoint != f"{phase}\n".encode():
            detail = bytearray(checkpoint)
            for stream in (interrupted.process.stdout, interrupted.process.stderr):
                with suppress(TimeoutError):
                    detail.extend(await asyncio.wait_for(stream.read(4096), 1))
            raise AssertionError((phase, detail.decode(errors="replace")))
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
    beam_paths = [argument for code_path in sorted((PROJECT / "_build/test/lib").glob("*/ebin"))
                  for argument in ("-pa", str(code_path))]
    with TemporaryDirectory(prefix="alchemy-blackbox-recovery-") as directory:
        cwd = Path(directory).resolve()
        state = cwd / "state"
        state.mkdir(mode=0o700)
        cases = [await check(cwd, state, phase, beam_paths)
                 for phase in ("parsing", "indexing", "publishing", "published")]
    path = Path("dist/bbx-2-recovery.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cases": cases}, indent=2) + "\n", encoding="utf8")
    print("Blackbox: interrupted imports recovered one complete snapshot with no staging files")


if __name__ == "__main__":
    asyncio.run(main())
