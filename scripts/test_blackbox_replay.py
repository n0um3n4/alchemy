"""Replay a sealed trace with different processing settings and compare rule revisions."""

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from test_blackbox import EXECUTABLE, MODERN, TOOLS, call, initialize_tools, run, start_probe


EARLY = "duplicate_commit_v1"
LATEST = "duplicate_commit_latest_v2"


def trace(source):
    events = [
        ("committed", "order_a", 1), ("worker_crashed", "order_a", 1),
        ("redelivered", "order_a", 2), ("committed", "order_a", 2),
        ("worker_crashed", "order_a", 2), ("redelivered", "order_a", 3),
        ("committed", "order_a", 3), ("committed", "order_b", 1), ("committed", "order_b", 2),
    ]
    return {
        "schema_version": 1, "artifact_id": source, "run_id": "synthetic_run",
        "kind": "failure_trace", "producer": "ackcident",
        "payload": {"events": [
            {"seq": seq, "event": event, "operation_id": key, "attempt": attempt}
            for seq, (event, key, attempt) in enumerate(events, 1)
        ]},
    }


def archived(cwd, state, workspace, operation):
    result = subprocess.run([EXECUTABLE, operation, state, workspace, "evidence"],
                            cwd=cwd, timeout=10, check=True, capture_output=True)
    assert not result.stderr
    return result.stdout


async def main():
    with TemporaryDirectory(prefix="alchemy-blackbox-replay-") as temporary:
        cwd = Path(temporary).resolve()
        state = cwd / "state"
        state.mkdir(mode=0o700)
        file = cwd / "trace.json"
        encoded = json.dumps(trace("evidence")).encode()
        file.write_bytes(encoded)
        settings = (("first", "1", "64"), ("split", "2", "127"), ("parallel", "4", "1024"))
        for workspace, workers, chunk in settings:
            run(cwd, "import-trace", state, workspace, file, EARLY, workers, chunk)
        manifests = [archived(cwd, state, workspace, "trace-manifest") for workspace, _, _ in settings]
        findings = [archived(cwd, state, workspace, "trace-findings") for workspace, _, _ in settings]
        assert len(set(manifests)) == len(set(findings)) == 1
        manifest = json.loads(manifests[0])
        assert manifest["source_sha256"] == sha256(encoded).hexdigest()
        assert manifest["rule_revision"] == EARLY and manifest["record_count"] == 9
        assert [record["seq"] for record in json.loads(findings[0])["findings"][0]["evidence"]] == [1, 4]

        run(cwd, "import-trace", state, "other_rule", file, LATEST, "4", "256")
        replay_manifest = json.loads(archived(cwd, state, "other_rule", "trace-manifest"))
        assert replay_manifest == {**manifest, "rule_revision": LATEST}
        updated = json.loads(archived(cwd, state, "other_rule", "trace-findings"))
        assert [record["seq"] for record in updated["findings"][0]["evidence"]] == [4, 7]
        assert updated["findings"][1] == json.loads(findings[0])["findings"][1]

        file.write_text(json.dumps(trace("another_source")), encoding="utf8")
        run(cwd, "import-trace", state, "first", file, LATEST, "3", "64")
        run(cwd, "import-trace", state, "first", file, "unregistered", "3", "64", error="invalid_input")
        async with start_probe([EXECUTABLE, "stdio", state, "first"], cwd) as wire:
            meta = await initialize_tools(wire, MODERN, TOOLS)
            left = await call(wire, meta, 4, "blackbox_investigate", {"source_id": "evidence"})
            right = await call(wire, meta, 5, "blackbox_investigate", {"source_id": "another_source"})
            compared = await call(wire, meta, 6, "blackbox_compare", {
                "left_report_id": left["report_id"], "right_report_id": right["report_id"],
            })
            assert compared["left_rule_revision"] == EARLY and compared["right_rule_revision"] == LATEST
            assert compared["left_coverage"] == compared["right_coverage"] == "complete"
            assert not compared["truncated"]
            assert [reference["seq"] for reference in compared["removed"][0]["evidence"]] == [1, 4]
            assert [reference["seq"] for reference in compared["added"][0]["evidence"]] == [4, 7]
            equal = await call(wire, meta, 7, "blackbox_compare", {
                "left_report_id": right["report_id"], "right_report_id": right["report_id"],
            })
            assert equal["added"] == equal["removed"] == []
            assert await wire.finish() == (b"", b"")

    path = Path("dist/bbx-2-replay.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "settings": settings, "manifest": manifest, "changed_manifest": replay_manifest,
        "findings_digest": sha256(findings[0]).hexdigest(), "compared": compared,
    }, indent=2) + "\n", encoding="utf8")
    print("Blackbox: identical findings under three import settings and an attributable rule change")


if __name__ == "__main__":
    asyncio.run(main())
