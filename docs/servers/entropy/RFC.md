# RFC ENT-001 · Entropy source impact and architecture drift

**Status** · Proposed for the first stable contract  
**Decision record** · [Read immutable snapshots](ADR.md)

A reviewer changing `Inventory.Store` wants to know who depends on it. A useful answer includes a path, a revision and the limits of the analyzer. Historical co-change offers a second clue. Keep those two sources of evidence distinguishable.

## Inputs and boundaries

A trusted importer registers immutable base and head trees with a source registry. Identifiers resolve in the caller's scope. The synthetic M4 case uses the following `git_diff` payload.

```json
{
  "base": "fixture-base",
  "head": "fixture-head",
  "files": ["lib/inventory/store.ex"]
}
```

Path entries are relative, normalized UTF-8 names. Check the set against the registered tree delta. Reject absolute paths, traversal, duplicate normalized names and a mismatch. Record old and new names for moves. The importer treats uncertain moves as deletion plus addition. Refuse a truncated delta. A limited source analysis may still produce a partial report.

The analyzer reads bounded source blobs. Skip symlinks, submodules, binaries and vendored or generated paths by a versioned policy. Record counts and exclusion reasons. Reject a request beyond the configured total byte or object budget. Parse without evaluating repository code. Keep author names, commit messages, comments, literal values, source excerpts and absolute paths out of results. Treat even module names as untrusted text and limit display to approved identifiers.

## MCP surface

| Tool | Required arguments | Result |
|---|---|---|
| `entropy_index` | `snapshot_id` | Index reference, syntax coverage and per-reason counts |
| `entropy_impact` | `diff_id` | An `impact_report` referencing the diff |
| `entropy_explain` | `report_id`, `module` | One shortest witness path with edge provenance or an explicit absence of a known path |
| `entropy_drift` | `diff_id`, `policy_id` | Added and removed layer violations, cycles and per-function branch deltas |
| `entropy_coupling` | `history_id`, `module` | Pair counts, window, exclusions and ranking |

The integration example calls `entropy_impact` with the registered diff.

```json
{"name":"entropy_impact","arguments":{"diff_id":"diff-1"}}
```

A reviewed registry maps the worker to an ACKcident scenario. The output artifact uses the shared envelope and this `impact_report` payload.

```json
{
  "changed": ["Inventory.Store"],
  "affected": ["Inventory.Worker"],
  "suggested_scenarios": ["worker_crash_after_commit"],
  "coverage": "partial",
  "unresolved_edges": 1
}
```

In this fixture `Inventory.Worker` calls `Inventory.Store` directly and also performs a dynamic call with an unknown target. The explicit edge justifies the suggestion. The unknown target prevents a complete result. With no matching scenario map, return an empty list. The caller owns scheduling and retains mandatory test coverage. No scenario is executed by Entropy.

Use opaque scoped cursors for large lists, with the index generation bound to each cursor. Return a retryable busy response on saturation. On cancellation, discard unpublished state and release the analysis permit. Reject unknown revisions, incompatible policies and stale cursors explicitly.

## Algorithms and interpretation

1. Identify Rust modules by package, target and qualified path. Identify Elixir modules by application and fully qualified name. Short display names in the example are unique within its registered repository. Keep base and head identities separate during extraction.
2. Resolve a conservative subset of explicit Rust paths and imports and Elixir aliases and literal module calls. Label the evidence type and span. Record dynamic calls, macro-generated targets and unresolved conditional branches separately. Never guess from name similarity.
3. Store directed edges from consumer to dependency. For each revision, run reverse reachability from changed modules. Combine both sets, remove the changed modules and sort deterministically. This retains dependents of deleted modules. Emit `partial` on skipped relevant inputs, unsupported syntax, unresolved edges or incomplete traversal. A complete result only covers the declared static model.
4. Compute strongly connected components using an iterative algorithm. A cycle requires a component of size greater than one or a self-edge. Construct one actual cycle per component and a reproducible shortest path for impact explanations. A sorted member list alone cannot prove adjacency.
5. Report branching per function as one plus the declared decision increments. Version the grammar and counting rules together. Compare only like-for-like stable identifiers. A layer violation follows an explicit policy. A high count alone cannot establish a violation.

Extractor `entropy_static_v3` indexes explicit top-level Elixir module declarations in source order. Alias resolution and branch counts use each module's own body. A changed file contributes every recorded module to the impact roots. Nested modules and dynamic definitions still yield partial coverage through the existing unresolved diagnostics.

For historical coupling, count distinct eligible commits touching modules A and B over a declared first-parent window. Exclude merges and commits touching more than 50 modules by default. Publish exclusion counts, shallow-history flags and the actual denominator. Rank using the Jaccard coefficient.

```text
touches(A) = 6    touches(B) = 4    touches(A and B) = 3
J(A,B) = 3 / (6 + 4 - 3) = 3/7
```

An empty union has no score. Default to three joint commits before ranking. Co-change does not establish a runtime dependency or predict maintenance costs. Any future predictive model needs evaluation on held-out repositories and time windows.

## Operation and validation

Key indexes by repository scope, tree digest, parser revision, extraction policy and language profile. Key derived reports additionally by diff, history window and mapping or rule revision. Stage each generation separately, validate its manifest, then publish atomically. Readers pin a generation. Purge expired data only after readers release it.

Before rollout, replay the reviewed corpus, compare new and old reports on the same snapshots and sample partial-coverage diagnostics. During rollout, watch parse failures, unresolved share, queue wait, cancellation latency and peak memory, partitioned by language and extractor revision. Restore the previous release on an unexplained golden difference, data exposure or resource breach. Rebuild affected indexes from registered inputs. See [qualification targets](ROADMAP.md).

References include [Rust conditional compilation](https://doc.rust-lang.org/reference/conditional-compilation.html), [Mix cross-reference categories](https://hexdocs.pm/mix/Mix.Tasks.Xref.html) and [Git tree diff semantics](https://git-scm.com/docs/git-diff-tree). Compiler output from trusted fixture builds can serve as a comparison oracle for the supported subset.
