# One synthetic reservation

Run `make demo` from the repository root to evaluate two versions of a worker's **recorded fixture**. The Rust program inspects the history and the Elixir program checks the trace. No broker, database, live worker, AI client or server is started.

| Source | Expected result |
|---|---|
| [Naive history](art_history.json) | [Two durable effects](art_verdict.json) |
| [Fixed history](art_history_fixed.json) | [One durable effect](art_verdict_fixed.json) |
| [Naive trace](art_source.json) | [Two different commit attempts at sequences 1 and 4](art_report.json) |
| [Fixed trace](art_source_fixed.json) | [No duplicate finding](art_report_fixed.json) |

[Diff](diff-1.json) and [impact](art_impact.json) are inputs and expectations for Entropy. The [naive](art_agent.json) and [corrected](art_agent_fixed.json) agent records show expected Synapse references. Both runs can be successful investigations, even when the application has a bug. These four files are static contracts. `make schema` validates the twelve artifacts and their links.

For live, release-blocking integration see [the M4 runbook](../../docs/operations/integration.md). A model can explain a trace. The decision about duplicate effects comes from a separate durable record.

## Fixture origins and data checks

The corpus consists of invented order, run and module identifiers. Each fixture has an origin entry that describes how it was authored. Keep the entry with the fixture when adding or changing examples. [Fixture origins](origins.toml)

`make schema` checks the origins, artifact schemas and references, and scans for the dummy sentinel and selected credential shapes. Its negative controls reject a marked synthetic log and a marked JSON snapshot. `make demo` captures both executable output streams and checks the successful results and diagnostics. It also supplies a marked field to each executable to verify the diagnostic on rejected input.

`make fixture-inventory` writes the origins, SHA-256 digests of the exact fixture bytes and negative control results to `dist/synthetic-corpus.json`. Corpus approval belongs to the data owner. [M0 evidence](../../docs/engineering/m0-evidence.md)
