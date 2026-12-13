"""Compare the candidate and frozen checker with independent synthetic expectations."""

import argparse
import asyncio
from collections import Counter
from hashlib import sha256
from itertools import chain, permutations, product
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import monotonic

from test_m4_compat import commit
from test_paradox import MODEL, MODERN, ROOT, TOOLS, call, cli, initialize_tools, records, start_probe
from test_paradox_beta import history, is_legal, operation


SEED = 72953
REPORT = Path("dist/par-3-shadow.json")


def encode(value):
    return (json.dumps(value, sort_keys=True) + "\n").encode()


def committed_register(source):
    return {row["op_id"]: row for row in source["payload"]["operations"] if row["outcome"] == "committed"}


def small_corpus():
    random = Random(SEED)
    for index in range(960):
        count = random.randint(2, 7)
        ticks = random.sample(range(1, 2 * count + 1), 2 * count)
        rows = []
        for step in range(count):
            start, end = sorted(ticks[2 * step:2 * step + 2])
            value = random.randint(-2, 2)
            if index % 23 == 0 and step == 0:
                rows.append(operation(f"op_{step}", start, end, outcome="unknown"))
            elif random.randrange(4) == 0:
                rows.append(operation(f"op_{step}", start, end, value=value, outcome="aborted"))
            elif random.randrange(2) == 0:
                rows.append(operation(f"op_{step}", start, end, value=value))
            else:
                rows.append(operation(f"op_{step}", start, end, result=value))
        source = history(f"small_{index}", rows, complete=index % 29 != 0)
        committed = committed_register(source)
        if not source["payload"]["complete"]:
            expected = ("inconclusive", "incomplete_history")
        elif any(row["outcome"] == "unknown" for row in rows):
            expected = ("inconclusive", "unknown_outcome")
        elif any(is_legal(order, committed) for order in permutations(committed)):
            expected = ("satisfied", "legal_order")
        else:
            expected = ("violated", "no_legal_order")
        yield source, expected


def large_corpus():
    # Nonoverlapping intervals force the last read to follow the last write.
    for seed, stale in product(range(10), (False, True)):
        rows = []
        for step in range(24):
            value = seed * 12 + step // 2
            order = step * 2 + 1
            if step % 2 == 0:
                rows.append(operation(f"op_{step}", order, order + 1, value=value))
            else:
                rows.append(operation(f"op_{step}", order, order + 1,
                                      result=value - int(stale and step == 23)))
        verdict = ("violated", "no_legal_order") if stale else ("satisfied", "legal_order")
        yield history(f"register_{seed}_{int(stale)}", rows), verdict

    # Every committed attempt takes effect. Only the final key can repeat.
    for seed, duplicate in product(range(10), (False, True)):
        rows = [
            {"op_id": f"op_{step}", "client_id": "worker", "action": "reserve",
             "key": f"order_{seed}_{0 if duplicate and step == 2047 else step}",
             "start_tick": 2 * step, "end_tick": 2 * step + 1, "outcome": "committed", "result": 1}
            for step in range(2048)
        ]
        source = history(f"reservation_{seed}_{int(duplicate)}", rows)
        source["payload"]["model"] = MODEL
        verdict = ("violated", "duplicate_effect") if duplicate else ("satisfied", "no_duplicate")
        yield source, verdict


def verify(source, analysis, expected):
    model = source["payload"]["model"]
    assert analysis["model"] == model
    assert (analysis["verdict"], analysis["reason"]) == expected
    witness = analysis["witness_op_ids"]
    if expected == ("satisfied", "legal_order"):
        assert is_legal(witness, committed_register(source))
    elif expected == ("violated", "no_legal_order"):
        ordered = sorted(committed_register(source).values(), key=lambda row: row["start_tick"])
        assert witness == [row["op_id"] for row in ordered]
    elif expected == ("violated", "duplicate_effect"):
        assert witness == ["op_0", "op_2047"]
    else:
        assert witness == []


async def checked(executable, cwd, state, source, expected):
    async with start_probe([executable, "stdio", state, "lab"], cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        verdict = await call(wire, meta, 4, "paradox_check", {"history_id": source["artifact_id"]})
        explanation = await call(wire, meta, 5, "paradox_explain", {"verdict_id": verdict["verdict_id"]})
        assert explanation["history_id"] == source["artifact_id"]
        verify(source, explanation, expected)
        assert await wire.finish() == (b"", b"")
        return explanation


async def rollback(cwd, candidate, baseline, file, source, expected):
    # Keep the baseline store and its read grants available while screening a candidate.
    old_state = cwd / "baseline"
    new_state = cwd / "candidate"
    for executable, state in ((baseline, old_state), (candidate, new_state)):
        cli(executable, cwd, "import", state, "lab", file)
        cli(executable, cwd, "grant", state, "lab", source["artifact_id"])
    original = await checked(baseline, cwd, old_state, source, expected)
    suspect = await checked(candidate, cwd, new_state, source, expected)

    started = monotonic()
    cli(candidate, cwd, "revoke", new_state, "lab", source["artifact_id"])
    async with start_probe([candidate, "stdio", new_state, "lab"], cwd) as wire:
        meta = await initialize_tools(wire, MODERN, TOOLS)
        await call(wire, meta, 4, "paradox_explain", {"verdict_id": suspect["verdict_id"]},
                   "unavailable_reference")
        assert await wire.finish() == (b"", b"")
    recovered = await checked(baseline, cwd, old_state, source, expected)
    assert len({record["verdict_id"] for record in (original, suspect, recovered)}) == 3
    assert records(new_state / "artifacts.sqlite", "verdicts") == 1
    assert records(old_state / "artifacts.sqlite", "verdicts") == 2
    return {"quarantined": suspect, "baseline": original, "replacement": recovered,
            "history_sha256": sha256(file.read_bytes()).hexdigest(),
            "elapsed_ms": round(1000 * (monotonic() - started))}


def main(candidate, beta_root):
    executables = {"candidate": candidate.resolve(), "baseline": beta_root.resolve() / "target/release/paradox"}
    report = {
        "source_commits": {"candidate": commit(ROOT), "baseline": commit(beta_root)},
        "build_sha256": {label: sha256(image.read_bytes()).hexdigest() for label, image in executables.items()},
        "seed": SEED,
        "cases": [],
    }
    REPORT.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="alchemy-paradox-shadow-") as tmp:
        cwd = Path(tmp)
        fixture = cwd / "history.json"
        try:
            for source, expected in chain(small_corpus(), large_corpus()):
                data = encode(source)
                fixture.write_bytes(data)
                entry = {"id": source["artifact_id"], "sha256": sha256(data).hexdigest(), "expected": expected}
                report["cases"].append(entry)
                for label, executable in executables.items():
                    entry[label] = cli(executable, cwd, "analyze", fixture)
                    verify(source, entry[label], expected)
            report["verdict_counts"] = dict(Counter(row["expected"][0] for row in report["cases"]))
            assert len(report["cases"]) == 1_000
            control, expected = next(iter(large_corpus()))
            fixture.write_bytes(encode(control))
            report["rollback"] = asyncio.run(rollback(cwd, executables["candidate"], executables["baseline"],
                                                       fixture, control, expected))
        except Exception as failure:
            report["failure"] = type(failure).__name__
            if fixture.is_file():
                case = fixture.read_bytes()
                REPORT.with_name(f"par-3-shadow-failed-{sha256(case).hexdigest()[:12]}.json").write_bytes(case)
            raise
        finally:
            REPORT.write_bytes(encode(report))
    print("Paradox: 1,000 shadow checks agreed with the oracle and rollback recovered the saved history")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, default=ROOT / "target/release/paradox")
    parser.add_argument("--beta-root", type=Path, required=True)
    args = parser.parse_args()
    main(args.candidate, args.beta_root)
