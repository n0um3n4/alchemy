# Blackbox delivery plan

Blackbox reconstructs incidents from approved, local evidence. An engineer should be able to inspect the records behind every finding, tell when their order is uncertain and repeat the investigation with a pinned rule set. The [RFC](RFC.md) defines ingestion and release tests. The [ADR](ADR.md) records why the product works offline.

## BBX-1 Prototype an evidence-backed timeline

Start in M2 after M1 establishes artifact validation, scoped access and synthetic fixtures. Use Elixir/OTP for bounded ingestion, indexing and queries. Keep networking disabled in the test environment.

- [x] **BBX-1.1** As a developer, I can investigate an ordered failure trace by opaque ID.
  - Compare golden outputs for four events ending in a second commit and for the same trace ending in deduplication. Assert exact evidence references and no duplicate finding in the second case.
- [x] **BBX-1.2** As a maintainer, I can import a sanitized local OpenTelemetry sample.
  - Validate supported OTLP JSON log and span fixtures, including absent event time, unknown attributes, malformed identifiers and duplicate rows. Check the accepted, rejected and deduplicated counts against the source manifest.
- [x] **BBX-1.3** As a responder, I can see which events definitely preceded another.
  - Use two clocks with overlapping uncertainty intervals and reversed wall-clock order. Assert preservation of valid parent relationships, explicit unknown ordering and a gap for inconsistent sequence constraints.
- [x] **BBX-1.4** As a reviewer, I can inspect findings without exposing free text.
  - Insert unique synthetic secret markers into messages, stack frames, resource attributes and deployment notes. Scan tool output, temporary indexes, error paths and logs. Require zero marker matches.

Run `make test-blackbox` to reproduce the [offline prototype](../../../elixir/blackbox/README.md) evidence on both MCP revisions. The harness runs with networking isolated and stores sanitized results in `dist/bbx-1-wire.json`.

## BBX-2 Beta with deployment and queue evidence

At M3, add versioned investigation rules and independently labeled data. Freeze the evaluation set before tuning thresholds.

- [x] **BBX-2.1** As a service owner, I can compare service behavior around a deployment.
  - Run the deployment rule on a known regression, an unrelated service rollout, a traffic shift and a low-volume interval. Require cohort sizes, error counts, effect size and the correct abstention reasons.
  - Run `make test-blackbox-deployment` for the labeled cohort cases, scoped evidence resolution and the five-point boundary. The harness records the results in `dist/bbx-2-deployment.json`.
- [x] **BBX-2.2** As a queue operator, I can distinguish backlog growth from repeated attempts.
  - Test rising queue depth with stable retries, a retry burst at stable depth and missing samples. Verify the separate metrics, exact supporting record references and a gap where classification is unsafe.
  - `make test-blackbox-queue` verifies seven labeled cases and saves reported totals, evidence references and gaps in `dist/bbx-2-queue.json`.
- [x] **BBX-2.3** As a reviewer, I can reproduce a report and understand what changed.
  - Replay the same sealed bundle under different worker counts and input chunk sizes. Compare canonical findings byte for byte. Change one rule version and check that the manifest and relevant finding change.
  - `make test-blackbox-replay` compares sealed results under three importer configurations and records the finding changed by the alternate rule in `dist/bbx-2-replay.json`.
- [x] **BBX-2.4** As a platform operator, I can resume an interrupted import without mixing snapshots.
  - Interrupt parsing, indexing and publication independently. Verify that readers see only a complete snapshot and that restarting the import leaves no duplicated events or abandoned temporary files.
  - `make test-blackbox-recovery` stops the importer at parsing, indexing and both sides of publication. It records visibility, idempotent retry and absence of leftover staging files in `dist/bbx-2-recovery.json`.

## BBX-3 Release candidate with measured accuracy

Integrate with ACKcident and the optional Synapse adapter at M4. Complete the following in M5 before the [shared M6 release decision](../../../ROADMAP.md).

- [x] **BBX-3.1** As a suite integrator, I can trace an agent's finding back to the original events.
  - Run both M4 traces through direct and delegated investigation. Compare evidence and gap sets, test revoked source access and prove that imported strings cannot trigger tool calls.
  - `make test-m5-delegation` replays the recorded RabbitMQ traces and a generated sequence gap on both MCP revisions. It resolves every cited event and records the direct report, delegated references and observed downstream calls in `dist/m5-delegation.json`.
- [x] **BBX-3.2** As a reviewer, I can evaluate the accuracy of each rule.
  - Publish the held-out labels, per-rule confusion matrices, abstention counts and contradictions. Require every RFC accuracy and evidence threshold to pass independently.
  - `make test-blackbox-accuracy` checks the four rules against the frozen held-out corpus. Both isolated runs scored every case correctly, abstained on all 200 ambiguous cases and resolved all 4,370 evidence references. [Labels and matrices](../../../elixir/blackbox/README.md#held-out-accuracy)
- [x] **BBX-3.3** As a platform operator, I can plan capacity for large offline investigations.
  - Publish three cold-ingestion trials and the concurrent query benchmark under the RFC resource limits. Include OS memory measurements, disk usage and a rejected oversized input.
  - Three hosted imports of the 256 MiB source finished in 4.97 to 6.18 seconds. Eight readers verified all 12,000 pages at 6.72 ms p95. Peak reader RSS was 675,144 KiB, temporary index space stayed below 65 MiB and the oversized file left no staged index. [Capacity measurements](../../../elixir/blackbox/README.md#large-offline-otlp-cases)
- [x] **BBX-3.4** As a release engineer, I can replace a bad rule set without losing a case.
  - Deploy the candidate alongside the prior version, inject an incorrect finding and perform the documented rollback. Attach the evidence diff, recovery time, previous report digest and cleanup audit.
  - `make test-blackbox-rollback M4_BETA_ROOT=/path/to/built-beta` detects an erroneous duplicate claim about two different orders and restores both sealed reports on the frozen beta. [Rollback evidence](../../../elixir/blackbox/README.md#rule-canary-and-rollback)
