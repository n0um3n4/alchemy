# First implementation sprint

**Goal** An engineer can reproduce the evidence checks in a clean checkout and review the smallest proposed MCP interaction. Complete M0 before merging M1 implementation. Work estimates here are sequencing guidance, not extra milestones.

| Order | Story | Suggested branch | Deliverable and stop condition |
|---|---|---|---|
| 1 | M0.1 | `ci/m0.1-reproducibility` | Run `make ci` twice on fresh workers. Save exact versions and timings, and temporarily inject one failing test per language to demonstrate that CI blocks it. Remove deliberate failures. |
| 2 | M0.2 | `docs/m0.2-review` | Turn on required checks and review. Exercise the pull request template with a single fixture change and verify rollback. |
| 3 | M0.3 | `test/m0.3-data-boundary` | Inventory every fixture generator and data source. Add log, screenshot and crash-report redaction regressions with marked dummy values. |
| 4 | M0.4 | `build/m0.4-license-inventory` | Resolve dependency licenses, include required notices and inspect an archive built from a clean source commit. |
| 5 | M1.1 | `feat/m1.1-stdio-probe` | Build one test-only `alchemy_probe` in each SDK. Return a bounded revision and echo a synthetic ID. Exercise modern discovery, legacy initialization and two separate clients. Keep the probe out of public tool lists. |

## First product preview after M1

Start with the post-commit barrier. Implement the independent history recorder before optimizing the scheduler. Introduce a failing integration test using the naive worker, then run the same barrier with a transactionally guarded worker. Retain the redelivery in both cases. Review the evidence with a separate database read.

A strong two-minute demonstration shows the question, the failure, the exact witness and the corrected run in that order. Include one example with missing evidence so a viewer sees the limit of the claim. Report the number of reproducible trials only after measurement.
