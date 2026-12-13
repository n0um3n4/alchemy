# Paradox delivery plan

**Owner** · Rust correctness maintainer, with an independent reviewer for the sequential model and the reference checker.

An engineering team wants an answer it can verify without trusting a language model. Begin with duplicate effects in a job queue. Add bounded linearizability checking for a single register only after the evidence and uncertainty rules work end to end.

Read the [suite roadmap](../../../ROADMAP.md), [model contract](RFC.md) and [decision record](ADR.md). Thresholds are proposed release requirements. Record actual results with the exact inputs and build for every candidate.

## PAR-1 Prototype a duplicate-effect checker

**M2 entry** requires the M1 envelope, approved history examples, scoped artifact reader and shared stdio test harness. Use a pure Rust library with no MCP, network or database dependencies in its decision path.

- [x] **PAR-1.1** As a fixture author, I can discover why an input is invalid before analysis starts.
  - Publish schemas and semantic validation for interval order, action, result domain and ID uniqueness. Test mismatched model tags, conflicting attempt IDs, unsafe integers, same-client overlap, invalid outcomes and unsupported versions. Assert predictable error codes and zero verdict writes for all malformed inputs.
- [x] **PAR-1.2** As a queue developer, I can distinguish two deliveries from two durable effects.
  - Test a deduplicated retry, two committed effects, an abort, two independent orders, a missing ending and an unresolved operation. Include a history containing both an unrelated unknown and a confirmed duplicate. Assert the exact verdict, reason and witness for each.
- [x] **PAR-1.3** As a reviewer, I can recover the evidence behind an MCP response.
  - Ship check and explain tools backed by the same library as the CLI. Compare all three verdict classes across interfaces. Verify that each witness resolves inside its input and that a revoked read grant prevents subsequent explanation.

**Exit** requires a checked-in synthetic corpus with independently specified expected answers. Pin the case of zero effects as satisfying the at-most-once property. The experiment runner must test eventual completion separately.

Run `make test-paradox` for the [seven-case corpus](../../../examples/paradox/reservation-cases.json), malformed imports, CLI and stdio parity, witness verification, and grant revocation. The [operator guide](../../../servers/paradox/README.md) describes the evidence and live handoff.

## PAR-2 Beta with a bounded single-register search

**M3 entry** requires a written sequential specification, the first corpus and an independent implementation plan for the oracle. Freeze the model semantics before tuning performance.

- [x] **PAR-2.1** As a distributed systems engineer, I can check whether observed register reads admit a legal order.
  - Build a precedence graph and deterministic backtracking search. Test a stale nonoverlapping read, a legal overlapping read, two competing writes and a case where the first legal-looking branch fails. Independently apply each returned successful order and verify all reads and precedence constraints.
- [x] **PAR-2.2** As a correctness reviewer, I can detect false conclusions introduced by pruning.
  - Compare optimized search with direct permutation enumeration for 10,000 seeded histories of up to seven operations. Include repeated values, wide overlap and invalid return values. Require zero verdict disagreements on fully explored cases, no unexpected budget exits on this corpus, and a saved reproducer for any discrepancy.
- [x] **PAR-2.3** As a client developer, I can distinguish incomplete observation, search exhaustion and invalid input.
  - Force one-state, tiny-memory and short-clock budgets in separate tests. Cancel in the middle of an expansion. Assert an inconclusive result for budget exhaustion, no completed verdict for cancellation and immediate release of the execution permit on both paths.
- [x] **PAR-2.4** As a maintainer, I can replay an explanation after a dependency upgrade.
  - Preserve model revision, build identity and charged search counters in the analysis record. Replay the corpus under input permutation and stable renaming. Compare verdicts and validate witnesses after mapping identifiers back. Fail on unreviewed semantic changes.

Run `make test-paradox-beta` for the 10,000-history oracle comparison and nine-case wire corpus on both MCP revisions. The test verifies witness replay, permutation and renaming, build digest and analysis charge persistence, and permit release on all budget exits. See the [operator guide](../../../servers/paradox/README.md).

**M4 integration** feeds [ACKcident](../ackcident/RFC.md) histories directly by ID. The naive post-commit crash must yield a duplicate witness. Replaying the fixed worker must produce a fresh history and a satisfied verdict. Run truncated and unresolved variants too. Assert both verdicts link to their own inputs and that a failure trace cannot be passed as a history. Recheck the minimized failing schedule from fresh evidence.

## PAR-3 Release candidate with independent evidence

**M5 entry** requires M4 transcripts and a second review of resource caps, precedence and uncertainty semantics.

- [x] **PAR-3.1** As a release engineer, I can predict analysis costs under load.
  - Run the [qualification workloads](RFC.md#qualification-workloads) three times on the reference machine. Publish p50, p95, p99, peak resident memory, cancellation delay and verdict counts by workload. Every trial must meet the targets. Keep inconclusive cases in the denominator.
  - Three reference trials verified 12,600 durable verdicts and 300 cancellations. All trials met the latency and memory targets and retained the 300 bounded-search inconclusive verdicts. [Timings and stored outcomes](../../../servers/paradox/README.md#reference-workload)
- [x] **PAR-3.2** As a service operator, I can trust the service after malformed or computationally expensive inputs.
  - Fuzz parsing and state transitions for at least one CPU-hour each. Soak at the concurrency ceiling for two hours with 10% cancelled requests. Require zero crashes, leaked execution permits, partial publications or incorrect conclusive results. Restart during publication and verify atomic visibility.
  - The hosted run measured two CPU-hours of fuzzing across both targets and a 7,200.006-second soak. All 492,678 uncancelled verdicts matched their expected outcomes, and each of 54,742 cancellations left zero publications. The restart drill discarded all three staged writes and the retry published them atomically. [Qualification results and raw evidence](../../../servers/paradox/README.md#soak-and-parser-qualification)
- [x] **PAR-3.3** As a CI owner, I can roll out a checker without silently changing merge decisions.
  - Shadow the previous approved checker for 1,000 synthetic checks. For the first release, use the independent oracle on small cases and reviewed expected results on larger fixtures. Require zero unexplained changes and a successful rollback drill before enforcing decisions.
  - `make test-paradox-shadow M4_BETA_ROOT=/path/to/built-beta` compares both checkers against 960 independently enumerated histories and 40 cases at the operation limits. It revokes access to the screened result and verifies a new result on the frozen beta using the same history. See `dist/par-3-shadow.json` for per-case results, build digests and the rollback timeline.

### Promotion and recovery

At M6, enable required checks only after the suite gates and a shadow run pass. In CI, only a satisfied result passes a required property. A violation fails it. Inconclusive evidence blocks promotion for review. Infrastructure failures follow a distinct retry path.

On a suspected false verdict, pause enforcement and block affected promotions. Identify results by model revision and build. Preserve immutable inputs and quarantine affected results in the index. Restore the prior approved binary or, on first deployment, keep the check blocked. Recompute under a new analysis ID, link replacements and rerun the independent oracle before resuming.
