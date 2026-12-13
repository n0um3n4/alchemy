"""Restore the synthetic M2 stores and exercise the beta readers."""

import asyncio
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import select
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from disposable_postgres import ADMIN, SERVER_ENV, disposable_postgres
from test_ack_lab import CRASH, LAB, ROOT, counts, run as ack_worker
from test_blackbox import run as blackbox
from test_entropy import cli as entropy
from test_paradox import TOOLS, call, cli as paradox
from test_synapse import EXECUTABLE, MODERN, PROJECT, initialize_tools, read_result, start_probe


EXAMPLE = ROOT / "examples/duplication"
BASELINE = "632fcb2db4fc5de67385ee27ee08bd34fe1f0222ae9f9689458b55a459146192"
ACK = ROOT / "target/debug/ackcident"
PAR = ROOT / "target/debug/paradox"
ENTROPY = ROOT / "target/release/entropy"
SCOPE = "restore_lab"
SYN_RUN = "f" * 32
ACK_RUN = "e" * 32
ACK_SCHEMA = """
CREATE TABLE runs (
    workspace TEXT NOT NULL,
    run_id TEXT NOT NULL,
    request_key TEXT NOT NULL,
    fingerprint BLOB NOT NULL CHECK (length(fingerprint) = 32),
    state TEXT NOT NULL CHECK (state IN ('admitted','running','reconciling','completed','failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 2),
    history_id TEXT,
    trace_id TEXT,
    ended_at INTEGER,
    PRIMARY KEY (workspace, run_id),
    UNIQUE (workspace, request_key)
) STRICT;
"""


def json_command(cwd, *args):
    process = subprocess.run(args, cwd=cwd, check=True, capture_output=True, timeout=10)
    assert not process.stderr
    return json.loads(process.stdout)


def private(cwd, name):
    path = cwd / name
    path.mkdir(mode=0o700)
    return path


def sqlite_backup(source, destination):
    with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(destination)) as restored:
            original.backup(restored)
            assert restored.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def interrupted_sqlite(database):
    writer = """
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("BEGIN IMMEDIATE")
    db.execute("UPDATE runs SET attempt_count = 1")
    print("uncommitted", flush=True)
    sys.stdin.read()
"""
    with subprocess.Popen([sys.executable, "-c", writer, database], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as process:
        try:
            assert select.select([process.stdout], [], [], 5)[0]
            assert process.stdout.readline() == b"uncommitted\n"
            with closing(sqlite3.connect(database)) as reader:
                assert reader.execute("SELECT attempt_count FROM runs").fetchone() == (2,)
        finally:
            process.kill()
            process.wait(timeout=5)


def check_ack(cwd):
    old = private(cwd, "ack_m2")
    target = private(cwd, "ack_beta")
    database = old / "runs.sqlite"
    with closing(sqlite3.connect(database)) as db:
        db.executescript(ACK_SCHEMA)
        db.execute("INSERT INTO runs VALUES (?, ?, 'm2', zeroblob(32), 'completed', 2, 'history_m2', 'trace_m2', 1)",
                   (SCOPE, ACK_RUN))
        db.commit()
        assert db.execute("PRAGMA user_version").fetchone() == (0,)

    interrupted_sqlite(database)
    restored = target / database.name
    sqlite_backup(database, restored)
    args = ("status", target, SCOPE, json.dumps({"run_id": ACK_RUN}))
    result = json_command(cwd, ACK, *args)
    assert result == {"run_id": ACK_RUN, "state": "completed", "attempt_count": 2,
                      "history_id": "history_m2", "trace_id": "trace_m2"}
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
    remaining = json_command(cwd, ACK, "metrics", target, SCOPE)
    assert remaining["active_leases"] == 0

    future = private(cwd, "ack_future")
    sqlite_backup(restored, future / database.name)
    with closing(sqlite3.connect(future / database.name)) as db:
        db.execute("PRAGMA user_version = 999")
    denied = subprocess.run([ACK, "status", future, SCOPE, args[-1]], cwd=cwd,
                            capture_output=True, timeout=5)
    assert denied.returncode == 1 and denied.stdout == b""
    assert json.loads(denied.stderr)["code"] == "unsupported_schema"
    return {"from": 0, "to": 3, "attempts": 2, "future_version": "unsupported_schema", **remaining}


async def check_paradox(cwd):
    source = private(cwd, "par_m2")
    target = private(cwd, "par_beta")
    history = EXAMPLE / "art_history.json"
    paradox(PAR, cwd, "import", source, SCOPE, history)
    unknown = cwd / "future_history.json"
    unsupported = json.loads(history.read_bytes())
    unsupported["schema_version"] += 1
    unknown.write_text(json.dumps(unsupported), encoding="utf8")
    paradox(PAR, cwd, "import", source, SCOPE, unknown, error="unsupported_schema")
    paradox(PAR, cwd, "grant", source, SCOPE, "art_history")
    sqlite_backup(source / "artifacts.sqlite", target / "artifacts.sqlite")
    async with start_probe([PAR, "stdio", target, SCOPE], cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        checked = await call(wire, meta, 4, "paradox_check", {"history_id": "art_history"})
        assert checked["verdict"] == "violated" and checked["reason"] == "duplicate_effect"
        explanation = await call(wire, meta, 5, "paradox_explain", {"verdict_id": checked["verdict_id"]})
        assert len(explanation["witness_op_ids"]) == 2
        assert await wire.finish() == (b"", b"")
    return {"history": "art_history", "verdict": checked["verdict"], "attempts": 2,
            "future_version": "unsupported_schema"}


def check_blackbox(cwd):
    source = private(cwd, "bbx_m2")
    target = private(cwd, "bbx_beta")
    blackbox(cwd, "import-trace", source, SCOPE, EXAMPLE / "art_source.json")
    database = source / "blackbox.sqlite"
    with closing(sqlite3.connect(database)) as db:
        body, = db.execute("SELECT bytes FROM records WHERE id = 'art_source'").fetchone()
        old = json.loads(body)
        old.pop("manifest")
        data = json.dumps(old, separators=(",", ":")).encode()
        db.execute("UPDATE records SET bytes = ?, digest = ? WHERE id = 'art_source'",
                   (data, sha256(data).hexdigest().upper()))
        db.commit()

    sqlite_backup(database, target / database.name)
    manifest = blackbox(cwd, "trace-manifest", target, SCOPE, "art_source")
    assert manifest["coverage"] == "complete" and manifest["rule_revision"] == "duplicate_commit_v1"
    assert "source_sha256" not in manifest
    report = blackbox(cwd, "trace-findings", target, SCOPE, "art_source")
    assert len(report["findings"]) == 1
    return {"rule_revision": manifest["rule_revision"], "findings": 1, "records": manifest["record_count"]}


def check_entropy(cwd):
    tree = private(cwd, "tree")
    (tree / "lib.ex").write_text("defmodule Inventory.Store do\n  def run, do: 1\nend\n", encoding="utf8")
    source = private(cwd, "ent_m2")
    target = private(cwd, "ent_beta")
    entropy(ENTROPY, cwd, "snapshot", source, SCOPE, "source_m2", tree)
    sealed = source / SCOPE / "snapshot_source_m2.data"
    record = json.loads(sealed.read_bytes().split(b"\n", 1)[1])
    for key in ("extractor_revision", "mapping_revision", "functions", "parsed_sources"):
        record.pop(key)
    data = json.dumps(record, separators=(",", ":")).encode()
    sealed.write_bytes(sha256(data).hexdigest().encode() + b"\n" + data)
    shutil.copytree(sealed.parent, target / SCOPE)
    restored = entropy(ENTROPY, cwd, "inspect", target, SCOPE, "source_m2")
    assert restored["sources"] == record["sources"] and restored["functions"] == {}
    assert "extractor_revision" not in restored
    cycles = entropy(ENTROPY, cwd, "cycles", target, SCOPE, "source_m2")
    assert cycles["cycles"] == []
    return {"source_files": len(restored["sources"]), "cycles": cycles["cycles"]}


def pg_command(cluster, tool, *args):
    result = subprocess.run([cluster.binaries / tool, "--host", cluster.socket, "--user", ADMIN, *args],
                            env=SERVER_ENV, capture_output=True, timeout=20, check=True)
    assert result.stderr == b"", result.stderr


def check_postgres(cwd):
    archive = cwd / "m2.dump"
    artifact = {
        "schema_version": 1, "kind": "agent_run", "producer": "synapse",
        "run_id": SYN_RUN, "artifact_id": f"result_{SYN_RUN}",
        "input_ids": ["inventory_baseline", f"output_{SYN_RUN}"],
        "payload": {"state": "succeeded", "output_id": f"output_{SYN_RUN}"},
    }
    payload = {"artifact": artifact, "result": [{"role": "count", "value": 2},
                                               {"role": "discrepancy", "value": 1}]}
    with disposable_postgres() as old:
        old.sql((PROJECT / "test/fixtures/submissions-m2.sql").read_text(encoding="utf8"))
        old.sql((LAB / "priv/lab.sql").read_text(encoding="utf8"))
        old.sql("""
            INSERT INTO synapse_runs (run_id, workspace_id, actor_id, request_key, profile,
              profile_revision, input_id, state, artifact_id, result)
            VALUES (:'run', :'scope', 'actor', 'legacy', 'inventory_summary', 1,
              'inventory_baseline', 'succeeded', :'artifact', convert_to(:'body', 'UTF8'));
            INSERT INTO synapse_events VALUES
              (:'run', 1, 'admitted', NULL, statement_timestamp()),
              (:'run', 2, 'succeeded', NULL, statement_timestamp());
            """, variables=(("run", SYN_RUN), ("scope", SCOPE),
                            ("artifact", artifact["artifact_id"]), ("body", json.dumps(payload))))
        ack_worker(old, ACK_RUN, CRASH, "naive")
        effect = counts(old, ACK_RUN)
        assert effect == {"deliveries": 1, "attempts": 2, "effects": 2, "acknowledgements": 1}
        pg_command(old, "pg_dump", "--format=custom", "--file", archive, "postgres")

    with disposable_postgres() as restored:
        restored.sql("CREATE ROLE synapse_worker LOGIN; CREATE ROLE ackcident_worker LOGIN; CREATE ROLE ackcident_observer LOGIN;")
        pg_command(restored, "pg_restore", "--exit-on-error", "--single-transaction",
                   "--dbname", "postgres", archive)
        assert counts(restored, ACK_RUN) == effect
        for name in ("leases.sql", "effects.sql", "diagnostics.sql", "diagnostics.sql"):
            restored.sql((PROJECT / f"priv/{name}").read_text(encoding="utf8"))
        assert read_result(EXECUTABLE, restored, cwd, SCOPE, SYN_RUN) == payload
        report = json_command(cwd, EXECUTABLE, "diagnostics", restored.socket, SCOPE, "actor",
                              SYN_RUN, "inventory_baseline")
        assert report["event_counts"] == {"admitted": 1, "succeeded": 1}
        assert all("model_digest" not in event for event in report["events"])
        ack_worker(restored, "restored_fixed", CRASH, "idempotent")
        replay = counts(restored, "restored_fixed")
        assert replay == {"deliveries": 1, "attempts": 2, "effects": 1, "acknowledgements": 1}
    return {"old_effects": effect, "new_effects": replay, "synapse_events": 2, "synapse_state": "succeeded"}


async def main():
    with TemporaryDirectory(prefix="alchemy-m3-restore-") as temp:
        cwd = Path(temp).resolve()
        evidence = {
            "baseline": BASELINE,
            "ackcident": check_ack(cwd),
            "paradox": await check_paradox(cwd),
            "blackbox": check_blackbox(cwd),
            "entropy": check_entropy(cwd),
            "postgresql": check_postgres(cwd),
        }
    path = Path("dist/m3-upgrade.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("M3: preserved earlier records, rejected a future journal and restored independent PostgreSQL counts")


if __name__ == "__main__":
    asyncio.run(main())
