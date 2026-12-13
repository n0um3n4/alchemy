# ADR ENT-001 · Analyze registered source snapshots without building the project

**Status** · Proposed  
**Scope** · Entropy source ingestion, caching and impact claims

## Context

The repository under review determines its own build scripts, dependencies and macro behavior. Running the build would give that code the analyzer's privileges. Reviewers also need results when dependencies are unavailable or a patch fails to compile.

## Decision

The v3 index records additional top-level Elixir modules alongside the original module field. A v2 snapshot reads as a single-module index when the added field is absent. Rebuild the index from sealed inputs to obtain the v3 interpretation. Drift comparisons use two snapshots with the same supported extractor revision. Retain the original workspace when testing rollback.

Analyze immutable blobs from a scoped registry with bounded, non-evaluating parsers. Retain file and span references for explicit edges, and mark uncertain targets unresolved. Include extraction policy and parser versions in cache keys. Use the union of impacts from base and head. A candidate test list may expand CI coverage. It may never remove required jobs.

## Alternatives

| Option | Benefit | Cost |
|---|---|---|
| Compiler or Mix invocation in the server | More resolved targets and language-specific metadata | Executes project-controlled code and makes results depend on the build environment |
| Plain text matching | Small dependency footprint | Comments and string literals look like calls, and alias handling becomes unreliable |
| Separate, attested compiler export | Richer edges with a distinct execution boundary | Requires another build pipeline, provenance checking and format compatibility |

## Consequences

Macro-heavy repositories may yield low coverage. Operators can inspect the unresolved share and see why a report is partial. Maintaining language fixtures is a recurring cost. An index can be discarded and rebuilt without changing source truth.

Revisit the third option if a reviewed benchmark shows that unresolved edges repeatedly hide relevant paths. Require an independently isolated producer, signed artifact provenance and a comparison of incremental cost against recall gains before accepting compiler-derived edges.
