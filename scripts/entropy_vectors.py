"""Synthetic acceptance vectors for v1 Entropy artifacts."""

import json

from demo import fixtures


def encode(fixture, **fields):
    return json.dumps({**fixture, **fields}).encode()


def git_diff_envelopes():
    fixture = fixtures()["diff-1"]
    payload = fixture["payload"]
    yield "shipped-diff", True, encode(fixture)
    for seed in range(1, 6):
        for name, paths in (
            ("rust", [f"crates/engine-{seed}/src/lib.rs"]),
            ("elixir", [f"lib/inventory/store_{seed}.ex"]),
            ("mixed", [f"src/Module_{seed}.rs", f"Apps/api/lib/worker-{seed}.ex"]),
            ("dotted", [f".config/v{seed}.2/rules.ex", f"pkg/.../item-{seed}.rs"]),
            ("root-files", [f"Makefile-{seed}", f".formatter-{seed}.exs"]),
        ):
            yield f"{name}-{seed}", True, encode(
                fixture, artifact_id=f"diff-{name}-{seed}",
                payload={"base": f"base_{seed}", "head": f"head_{seed}", "files": paths},
            )

    path_limit = "a" * 255 + "/" + "b" * 254 + "/x"
    yield "path-length-limit", True, encode(fixture, payload={**payload, "files": [path_limit]})
    paths = [f"src/changed_{index}.rs" for index in range(4096)]
    yield "file-count-limit", True, encode(fixture, payload={**payload, "files": paths})
    yield "too-many-files", False, encode(
        fixture, payload={**payload, "files": [*paths, "src/extra.rs"]},
    )

    for name, field, value in (
        ("wrong-kind", "kind", "impact_report"),
        ("wrong-producer", "producer", "entropy"),
        ("future-version", "schema_version", 2),
        ("decimal-version", "schema_version", 1.0),
        ("boolean-version", "schema_version", True),
        ("empty-artifact", "artifact_id", ""),
        ("path-run-id", "run_id", "../run"),
        ("unexpected-parents", "input_ids", ["another_diff"]),
        ("extra-envelope-field", "extra", None),
        ("null-payload", "payload", None),
        ("positional-payload", "payload", [payload["base"], payload["head"], payload["files"]]),
    ):
        yield name, False, encode(fixture, **{field: value})

    for name, field, value in (
        ("path-base-id", "base", "base/tree"),
        ("overlong-head-id", "head", "a" * 65),
        ("empty-head-id", "head", ""),
        ("nonstring-head-id", "head", True),
        ("empty-files", "files", []),
        ("string-files", "files", "src/lib.rs"),
        ("duplicate-files", "files", ["src/lib.rs", "src/lib.rs"]),
        ("blank-path", "files", [""]),
        ("absolute-path", "files", ["/src/lib.rs"]),
        ("traversal", "files", ["../lib.rs"]),
        ("nested-traversal", "files", ["src/../lib.rs"]),
        ("current-directory", "files", ["./src/lib.rs"]),
        ("nested-current-directory", "files", ["src/./lib.rs"]),
        ("empty-component", "files", ["src//lib.rs"]),
        ("trailing-slash", "files", ["src/lib.rs/"]),
        ("backslash", "files", [r"src\lib.rs"]),
        ("unicode-path", "files", ["src/été.rs"]),
        ("newline-path", "files", ["src/lib.rs\n"]),
        ("space-in-path", "files", ["src/a b.rs"]),
        ("overlong-path", "files", [path_limit + "x"]),
        ("nonstring-path", "files", [0]),
        ("extra-payload-field", "extra", None),
    ):
        yield name, False, encode(fixture, payload={**payload, field: value})

    yield "missing-head", False, encode(fixture, payload={"base": payload["base"], "files": payload["files"]})
    encoded = encode(fixture)
    yield "duplicate-paths-field", False, encoded.replace(
        b'"files":', br'"\u0066iles": ["src/lib.rs"], "files":', 1,
    )
    yield "trailing-json", False, encoded + b" true"
    yield "envelope-size-limit", True, encoded.ljust(1_048_576)
    yield "envelope-over-size-limit", False, encoded.ljust(1_048_577)


def impact_report_envelopes():
    fixture = fixtures()["art_impact"]
    payload = fixture["payload"]
    max_integer = 2**53 - 1
    yield "shipped-report", True, encode(fixture)
    for seed in range(1, 6):
        for name, coverage, count, scenarios in (
            ("complete-unmapped", "complete", 0, []),
            ("complete-mapped", "complete", 0, payload["suggested_scenarios"]),
            ("partial-unmapped", "partial", seed, []),
            ("partial-mapped", "partial", seed, payload["suggested_scenarios"]),
            ("partial-zero", "partial", 0, []),
        ):
            yield f"{name}-{seed}", True, encode(
                fixture, artifact_id=f"report-{name}-{seed}", input_ids=[f"diff-{seed}"],
                payload={"changed": [f"Inventory.Store{seed}"],
                         "affected": [f"Inventory.Worker{seed}"],
                         "suggested_scenarios": scenarios,
                         "coverage": coverage, "unresolved_edges": count},
            )

    empty = {"changed": [], "affected": [], "suggested_scenarios": [],
             "coverage": "complete", "unresolved_edges": 0}
    yield "empty-report", True, encode(fixture, payload=empty)
    yield "signed-zero", True, encode(fixture, payload=empty).replace(
        b'"unresolved_edges": 0', b'"unresolved_edges": -0', 1,
    )
    yield "value-limits", True, encode(fixture, payload={
        **payload, "changed": ["A" * 128], "suggested_scenarios": ["s" * 64],
        "unresolved_edges": max_integer,
    })
    full = {
        **payload,
        "changed": [f"Changed.Module{index}" for index in range(4096)],
        "affected": [f"Affected.Module{index}" for index in range(4096)],
        "suggested_scenarios": [f"scenario-{index}" for index in range(4096)],
    }
    yield "entry-count-limits", True, encode(fixture, payload=full)
    for field, extra in (("changed", "Changed.Extra"), ("affected", "Affected.Extra"),
                         ("suggested_scenarios", "scenario-extra")):
        yield f"too-many-{field}", False, encode(fixture, payload={**full, field: [*full[field], extra]})

    for name, field, value in (
        ("wrong-kind", "kind", "git_diff"),
        ("wrong-producer", "producer", "importer"),
        ("future-version", "schema_version", 2),
        ("decimal-version", "schema_version", 1.0),
        ("boolean-version", "schema_version", True),
        ("empty-artifact", "artifact_id", ""),
        ("overlong-run-id", "run_id", "r" * 65),
        ("self-parent", "input_ids", [fixture["artifact_id"]]),
        ("empty-parents", "input_ids", []),
        ("multiple-parents", "input_ids", ["diff-1", "diff-2"]),
        ("path-parent", "input_ids", ["diff/test"]),
        ("extra-envelope-field", "extra", None),
        ("positional-payload", "payload", [[], [], [], "partial", 1]),
        ("null-payload", "payload", None),
    ):
        yield name, False, encode(fixture, **{field: value})

    for name, field, value in (
        ("complete-with-unresolved-edges", "coverage", "complete"),
        ("unknown-coverage", "coverage", "unknown"),
        ("negative-unresolved-edges", "unresolved_edges", -1),
        ("decimal-unresolved-edges", "unresolved_edges", 1.0),
        ("boolean-unresolved-edges", "unresolved_edges", True),
        ("unsafe-unresolved-edges", "unresolved_edges", max_integer + 1),
        ("changed-affected-overlap", "affected", payload["changed"]),
        ("duplicate-changed", "changed", payload["changed"] * 2),
        ("duplicate-affected", "affected", payload["affected"] * 2),
        ("duplicate-scenarios", "suggested_scenarios", payload["suggested_scenarios"] * 2),
        ("string-changed", "changed", "Inventory.Store"),
        ("map-affected", "affected", {"module": "Inventory.Worker"}),
        ("empty-module", "changed", [""]),
        ("overlong-module", "changed", ["A" * 129]),
        ("path-module", "affected", ["Inventory/Worker"]),
        ("newline-module", "affected", ["Inventory.Worker\n"]),
        ("unicode-module", "changed", ["Inventory.Étage"]),
        ("path-scenario", "suggested_scenarios", ["scenarios/run"]),
        ("overlong-scenario", "suggested_scenarios", ["s" * 65]),
        ("extra-payload-field", "extra", False),
    ):
        yield name, False, encode(fixture, payload={**payload, field: value})

    yield "missing-parent", False, encode({key: value for key, value in fixture.items()
                                         if key != "input_ids"})
    encoded = encode(fixture)
    yield "duplicate-coverage-field", False, encoded.replace(
        b'"coverage":', br'"\u0063overage": "partial", "coverage":', 1,
    )
    yield "trailing-json", False, encoded + b" true"
    yield "envelope-size-limit", True, encoded.ljust(1_048_576)
    yield "envelope-over-size-limit", False, encoded.ljust(1_048_577)
