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

| Artifacts | Origin |
|---|---|
| `diff-1.json`, `art_impact.json` | Hand-authored source change and expected impact for the synthetic inventory modules |
| `art_history*.json`, `art_source*.json` | Hand-authored reservation histories and worker traces for the two synthetic variants |
| `art_verdict*.json`, `art_report*.json` | Expected outputs for those inputs, verified by the Rust and Elixir demo programs |
| `art_agent*.json` | Hand-authored expected delegation references for the two reports |

The corpus consists of invented order, run and module identifiers. `make schema` scans the fixture files for the dummy sentinel and common credential shapes, and demonstrates that the scan rejects a temporary synthetic log containing the marker. `make demo` supplies the marker as an unexpected field to each fixture executable and checks stdout and stderr for disclosure. These checks cover the starter corpus and fixture executables. Corpus approval belongs to the data owner.
