# Entropy implementation plan

**Owner** · Rust analysis maintainer  
**Product question** · Which modules can this change affect, and which claims can the analyzer support with evidence?

Read the [suite milestones](../../../ROADMAP.md), [interface proposal](RFC.md) and [decision on source extraction](ADR.md). Each stage builds on the previous stage. The numbers below are acceptance targets to verify on a release build.

## ENT-1 Build a trustworthy graph

Start after M1. Deliver a local stdio prototype for M2.

- [x] **ENT-1.1** As a maintainer, I can analyze two registered snapshots of a synthetic repository without running project code.
  - **Acceptance** · Index both Rust and Elixir from immutable blobs. Include a malicious build script, an executable Mix file, a symlink outside the fixture and an oversized blob. Record skipped inputs and confirm that no sentinel file appears, no child process runs and no network request leaves the test sandbox.
- [x] **ENT-1.2** As a reviewer, I can see why one module depends on another.
  - **Acceptance** · Commit a reviewed oracle of at least 20 supported and ten unresolved references per language. Match every supported edge, source span and direction. Preserve the unresolved cases as diagnostics. Compare serialized results after reversing enumeration order.
- [x] **ENT-1.3** As a developer, I can inspect an actual cycle and a concrete path to a dependent.
  - **Acceptance** · Validate self-loops, diamonds, disconnected graphs and two cycles joined by one directed edge. Compare strongly connected components against mutual reachability on generated small graphs. Check every edge of each witness against the input.
- [x] **ENT-1.4** As an MCP client author, I can request an impact report without passing source text.
  - **Acceptance** · Run discovery, a successful request, a missing snapshot, a forbidden reference and cancellation through stdio. Store the transcripts with run identifiers normalized. Confirm that other clients cannot retrieve the first client's artifacts.

`make test-entropy` verifies the release binary against the [reference
oracle](../../../servers/entropy/tests/reference-oracle.json), traces three
isolated imports and exercises both MCP revisions. It writes the normalized
transcripts to `dist/ent-1-wire.json`. See the
[prototype setup](../../../servers/entropy/README.md) for supported syntax.

## ENT-2 Measure change over time

Enter with ENT-1 complete. Deliver a beta for M3 with two independent sources of evidence.

- [x] **ENT-2.1** As a reviewer, I can distinguish new architectural violations from inherited ones.
  - **Acceptance** · Compare base and head with one reviewed layer rule. Cover deletions, a split cycle, an expanded cycle and an unchanged legacy violation. Require a witness and source span for each new rule violation. Reject incompatible baselines.
  - `make test-entropy` records the layer rule, source spans and actual cycle witnesses on both protocol revisions in `dist/ent-2-drift.json`.
- [x] **ENT-2.2** As an architect, I can inspect how modules evolve together.
  - **Acceptance** · Reproduce the hand-calculated coupling example in the RFC. Test shallow history, a merge, a rename, a bulk reformat and a zero denominator. Report included and excluded counts with the analysis window.
  - `make test-entropy` reproduces the 3/7 Jaccard example on both revisions and records the eligible first-parent window and exclusions in `dist/ent-2-coupling.json`.
- [x] **ENT-2.3** As a maintainer, I can identify functions whose branching grew during a change.
  - **Acceptance** · Freeze an explicit per-language counting policy and fixtures for guards, match arms, nested functions and short-circuit operators. Show both counts for the same function key. Label ambiguous matches and suppress misleading deltas.
  - `make test-entropy` records both per-language counts, the stable function identifiers and suppressed ambiguous matches in `dist/ent-2-branching.json`.
- [x] **ENT-2.4** As a release engineer, I get the same result from a cold index and an incremental update.
  - **Acceptance** · Compare normalized output after each of 100 synthetic commits. Include deleted modules, an alias change, a parser upgrade and a mapping change. Inject an interrupted write. The next run must either reuse a verified generation or rebuild it.
  - `make test-entropy` compares both indexes at every synthetic commit, kills a staging writer, and verifies the sealed generation on retry. The report is `dist/ent-2-incremental.json`.

## ENT-3 Qualify the release candidate

Enter after M4. At the M4 integration test, change the synthetic inventory store and use its report to suggest a reviewed ACKcident scenario. Test the same diff with the mapping absent. Preserve mandatory tests in both cases.

- [x] **ENT-3.1** As a suite operator, I can predict analysis cost.
  - **Acceptance** · On four dedicated Linux CPU cores, 8 GiB RAM and local SSD, scan a published 50 MiB fixture of 5,000 source files, 10,000 modules and 40,000 resolved edges. Across 30 independent cold-index runs, target p95 ≤ 15 s and peak RSS ≤ 1 GiB. Across 100 warm queries affecting ≤ 200 nodes, target p95 ≤ 250 ms. Archive fixture digest, timings, build identity and OS cache policy.
  - The hosted reference run measured 4.51 s cold p95, 89,848 KiB peak RSS and 149.5 ms warm p95. Every warm query affected 98 modules. [Fixture and measurements](../../../servers/entropy/README.md#qualification-workload)
- [x] **ENT-3.2** As an operator, I can contain expensive and malformed inputs.
  - **Acceptance** · Run four concurrent requests for 60 minutes against a mixed corpus. Bound queue depth and memory, cancel a large traversal within two seconds, and reject excess work. Fuzz parsers and diff handling for one hour each. Preserve minimized failures and require zero unresolved crashes or hangs.
  - The hosted run completed 16,211 four-call waves in 3,600.11 seconds at 326,920 KiB peak RSS. The overload control admitted four requests and returned `busy` for eight. A large traversal cancelled in 4.95 ms. Both input workloads completed a CPU hour with zero failures. [Pressure and parser evidence](../../../servers/entropy/README.md#sustained-pressure)
- [x] **ENT-3.3** As a release engineer, I can recover from a bad parser release.
  - **Acceptance** · Shadow the candidate against the prior stable extractor or first-release baseline. Explain every changed golden result. Restore the prior build, invalidate the incompatible index and reproduce the reference report within ten minutes on the benchmark fixture. Attach the drill log to M5.
  - The hosted run reproduced all 40 verified edges and 20 unresolved references without golden changes. It quarantined the incompatible generation and restored the benchmark index and complete report in 5.14 seconds. [Rollback procedure and evidence](../../../servers/entropy/README.md#parser-rollback)

M6 requires the suite release review as well as this evidence. Publish supported syntax and known blind spots alongside every release.
