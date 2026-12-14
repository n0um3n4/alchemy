"""Install and exercise one prototype in a fresh process and network namespace."""

import argparse
import asyncio
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from disposable_postgres import disposable_postgres
from package_candidates import check_package, checksum, package_manifest
from test_ack_lab import LAB, counts
from test_ackcident import ROOT, finished
from test_synapse import poll, prepare, setup_command
from check_stdio import LEGACY, MODERN, PRODUCT_TOOLS, check_tool_failure, initialize_tools, start_probe
from jsonschema import Draft202012Validator


PRODUCTS = {
    "ackcident": ("ackcident_cancel", "ackcident_export_regression", "ackcident_list_scenarios",
                   "ackcident_minimize", "ackcident_replay",
                   "ackcident_run", "ackcident_status"),
    "paradox": ("paradox_check", "paradox_explain"),
    "blackbox": ("blackbox_compare", "blackbox_evidence", "blackbox_investigate", "blackbox_timeline"),
    "entropy": ("entropy_coupling", "entropy_drift", "entropy_explain", "entropy_impact", "entropy_index"),
    "synapse": ("synapse_cancel", "synapse_status", "synapse_submit"),
}
SOURCES = {
    "ackcident": ("target/release/ackcident", "elixir/ackcident/ackcident_lab"),
    "paradox": ("target/release/paradox",),
    "blackbox": ("elixir/blackbox/blackbox",),
    "entropy": ("target/release/entropy",),
    "synapse": ("elixir/synapse/synapse",),
}
FIXTURES = ROOT / "examples/duplication"
SYNTHETIC_MARKER = "synthetic_m5_reference_marker"


def host_command(cwd, env, *args):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, check=True, timeout=15)
    assert not result.stderr, result.stderr


def install(product, cwd):
    bindir = cwd / "bin"
    bindir.mkdir(mode=0o700)
    binaries = [Path(shutil.copy2(ROOT / source, bindir)) for source in SOURCES[product]]
    expected = {Path(source).name for source in SOURCES[product]}
    assert {path.name for path in bindir.iterdir()} == expected
    installed = {binary.name: sha256(binary.read_bytes()).hexdigest() for binary in binaries}
    return binaries, installed


def register(product, cwd, env, binary, state, fixtures):
    if product == "paradox":
        history = shutil.copy2(fixtures / "art_history.json", cwd)
        host_command(cwd, env, binary, "import", state, "lab", history)
        host_command(cwd, env, binary, "grant", state, "lab", "art_history")
        return "paradox_check", {"history_id": "art_history"}, {"verdict": "violated"}
    if product == "blackbox":
        trace = shutil.copy2(fixtures / "art_source.json", cwd)
        host_command(cwd, env, binary, "import-trace", state, "lab", trace)
        return "blackbox_investigate", {"source_id": "art_source"}, {"finding_count": 1}

    for revision, source in (("base", "pub fn reserve() -> u8 { 1 }"),
                             ("head", "pub fn reserve() -> u8 { 2 }")):
        tree = cwd / revision / "src"
        tree.mkdir(parents=True)
        (tree / "store.rs").write_text(source, encoding="utf8")
        (tree / "worker.rs").write_text("pub fn run() { crate::store::reserve(); }", encoding="utf8")
        host_command(cwd, env, binary, "snapshot", state, "lab", revision, tree.parent)
    host_command(cwd, env, binary, "diff", state, "lab", "edit", "base", "head")
    return "entropy_impact", {"diff_id": "edit"}, {"coverage": "complete", "unresolved_edges": 0}


def unpack(product, cwd, packages):
    manifest = package_manifest(packages)
    prefix = cwd / "package"
    prefix.mkdir(mode=0o700)
    check_package(packages, manifest, product, prefix)
    binaries = [prefix / "bin" / product]
    if product == "ackcident":
        binaries.append(prefix / "libexec/ackcident_lab")
    installed = {binary.name: checksum(binary) for binary in binaries}
    return prefix, binaries, installed, manifest["packages"][product]["sha256"]


async def check_reference_denial(command, cwd, env, version, tools, tool, arguments):
    field, = arguments
    failures = []
    async with start_probe(command, cwd, env=env) as probe:
        meta = await initialize_tools(probe, version, tools)
        for request_id, reference in enumerate((arguments[field], SYNTHETIC_MARKER), start=4):
            response = await probe.request(request_id, "tools/call", {
                **meta, "name": tool, "arguments": {field: reference},
            })
            await check_tool_failure(probe, response, "unavailable_reference", "resolve_reference")
            assert reference not in json.dumps(response), response
            body = response["result"]["structuredContent"].copy()
            del body["correlation_id"]
            failures.append(body)
        assert await probe.finish() == (b"", b"") and probe.process.returncode == 0
    assert failures[0] == failures[1], failures
    return {"tool": tool, "rejected_references": len(failures), "matched_error": failures[0]}


async def verify(product, packages=None, *, protocol_version=None):
    assert os.getpid() == 1, "run the install check in its own PID namespace"
    version = MODERN if protocol_version is None else protocol_version
    started = monotonic()
    names = PRODUCTS[product]
    tools = {name: PRODUCT_TOOLS[name] for name in names}
    with ExitStack() as stack:
        cwd = Path(stack.enter_context(TemporaryDirectory(prefix=f"alchemy-install-{product}-")))
        state = cwd / "state"
        state.mkdir(mode=0o700)
        prefix = None
        package_sha256 = None
        if packages is None:
            binaries, installed = install(product, cwd)
        else:
            prefix, binaries, installed, package_sha256 = unpack(product, cwd, packages)
        binary = binaries[0]
        env = {"PATH": f"{binary.parent}:{os.defpath}", "LC_ALL": "C.UTF-8"}
        db = None
        command = [binary, "stdio", state, "lab"]
        other_workspace = [binary, "stdio", state, "elsewhere"]

        if product in ("ackcident", "synapse", "blackbox"):
            escript = shutil.which("escript")
            assert escript is not None
            env["PATH"] = f"{binary.parent}:{Path(escript).parent}:{os.defpath}"

        if product == "ackcident":
            db = stack.enter_context(disposable_postgres())
            lab = prefix if prefix is not None else LAB
            db.sql((lab / "priv/lab.sql").read_text())
            command += ["--lab", binaries[1], db.socket]
            other_workspace += ["--lab", binaries[1], db.socket]
            tool, args, expected = "ackcident_run", {
                "scenario": "no_fault", "variant": "naive", "seed": 1, "request_key": "install_smoke",
            }, {"state": "admitted"}
        elif product == "synapse":
            db = stack.enter_context(disposable_postgres())
            if prefix is None:
                prepare(db)
            else:
                db.sql((prefix / "priv/submissions.sql").read_text())
            command = setup_command(binary, db, "lab")
            other_workspace = setup_command(binary, db, "elsewhere")
            tool, args, expected = "synapse_submit", {
                "profile": "inventory_summary", "input_id": "inventory_baseline",
                "request_key": "install_smoke",
            }, {"state": "queued"}
        else:
            fixtures = FIXTURES if prefix is None else prefix / "examples/duplication"
            tool, args, expected = register(product, cwd, env, binary, state, fixtures)

        async with start_probe(command, cwd, env=env) as wire:
            meta = await initialize_tools(wire, version, tools)
            error = await wire.request(4, "tools/call", {
                **meta, "name": tool, "arguments": {**args, "unexpected": SYNTHETIC_MARKER},
            })
            await check_tool_failure(wire, error, "invalid_input", "correct_request")
            assert SYNTHETIC_MARKER not in json.dumps(error), error
            for event in wire.events:
                if SYNTHETIC_MARKER in event.get("text", ""):
                    assert event["stream"] == "stdin", event
                    del event["text"]
            response = await wire.request(5, "tools/call", {**meta, "name": tool, "arguments": args})
            assert response["result"]["isError"] is False, response
            value = response["result"]["structuredContent"]
            Draft202012Validator(tools[tool]["outputSchema"]).validate(value)
            assert {key: value[key] for key in expected} == expected, value
            terminal = None
            if product == "ackcident":
                _, terminal = await asyncio.wait_for(finished(wire, meta, 5, value["run_id"]), 20)
                assert terminal["state"] == "completed" and terminal["attempt_count"] == 1
                assert counts(db, value["run_id"])["effects"] == 1
            if product == "synapse":
                terminal = await poll(wire, meta, value["run_id"])
                assert terminal["state"] == "succeeded" and terminal["attempt_count"] == 4
            if product == "paradox":
                proof = await wire.request(6, "tools/call", {
                    **meta, "name": "paradox_explain", "arguments": {"verdict_id": value["verdict_id"]},
                })
                explanation = proof["result"]["structuredContent"]
                assert proof["result"]["isError"] is False and explanation["witness_op_ids"] == ["op_1", "op_2"]
            assert await wire.finish() == (b"", b"") and wire.process.returncode == 0

        reference_tool, reference_args = tool, args
        if product in ("ackcident", "synapse"):
            reference_tool, reference_args = f"{product}_status", {"run_id": value["run_id"]}
        authority = {"workspace": await check_reference_denial(
            other_workspace, cwd, env, version, tools, reference_tool, reference_args,
        )}
        if product == "synapse":
            authority["actor"] = await check_reference_denial(
                setup_command(binary, db, "lab", "other"), cwd, env, version, tools, reference_tool, reference_args,
            )

        if product == "entropy":
            saved = subprocess.check_output(
                [binary, "report", state, "lab", value["report_id"]], cwd=cwd, env=env, timeout=10,
            )
            assert json.loads(saved)["payload"]["affected"] == ["crate.worker"]

        uninstall = None
        if prefix is not None:
            before = {path.relative_to(state): checksum(path) for path in state.rglob("*") if path.is_file()}
            if product != "synapse":
                assert before, product
            shutil.rmtree(prefix)
            assert not prefix.exists()
            assert {path.relative_to(state): checksum(path) for path in state.rglob("*") if path.is_file()} == before
            if product == "ackcident":
                assert counts(db, value["run_id"])["effects"] == 1
            elif product == "synapse":
                assert db.sql("SELECT count(*) FROM synapse_runs;", read_only=True) == "1"
            uninstall = {"package_removed": True, "owned_state_preserved": True, "retained_files": len(before)}

    return {"product": product, "protocol_version": version, "installed_sha256": installed,
            "package_sha256": package_sha256, "uninstall": uninstall, "authority": authority,
            "tool": tool, "result": value, "terminal": terminal, "exit_code": 0,
            "seconds": round(monotonic() - started, 3), "wire": wire.events}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("product", choices=PRODUCTS)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--packages", type=Path)
    parser.add_argument("--protocol-version", choices=(MODERN, LEGACY), default=MODERN)
    args = parser.parse_args()
    report = asyncio.run(verify(args.product, args.packages, protocol_version=args.protocol_version))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(f"{args.product}: independent install, discovery, authorized call, scope checks and clean EOF passed")
