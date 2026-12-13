# ACKcident delivery plan

**Owner** · Failure testing maintainer, with an Elixir reviewer for the worker and a Paradox reviewer for history semantics.

A queue delivers one order twice after a worker dies. Prove what happened at the database, change the worker, then repeat the same failure. The production deliverable is a local testing tool for isolated, synthetic workloads. Its release must never require access to a customer system.

Read the [suite roadmap](../../../ROADMAP.md), [protocol proposal](RFC.md) and [decision record](ADR.md). All numerical gates below are targets to verify on a documented reference runner.

## ACK-1 Prototype the lost acknowledgement

**M2 entry** requires the M1 artifact contract, an opaque store handle, stdio conformance tests and approved synthetic fixtures. Use fake adapters until their real counterparts pass isolation tests.

- [x] **ACK-1.1** As a developer, I can discover the available scenarios and start a bounded run against an isolated demo.
  - Implement list, run and status tools over the same Rust state machine as the local CLI. Capture a transcript showing a successful launch, an unavailable lab, a duplicate request and rejection of an extra target field before any resource allocation.
  - `make test-ackcident` exercises those calls through both negotiated MCP revisions and compares the result with CLI status.
- [x] **ACK-1.2** As a queue maintainer, I can reproduce the gap between a committed reservation and its acknowledgement.
  - Build the supervised Elixir worker, durable pending delivery and PostgreSQL ledger. Record one delivery, two attempts, one deliberate worker exit, two ledger entries and one final acknowledgement. An independent read-only assertion must confirm both effects.
  - Run the [socket-only PostgreSQL lab](../../../elixir/ackcident/README.md) to reproduce the counts.
- [x] **ACK-1.3** As a reviewer, I can inspect evidence even when a worker never reports its final result.
  - Persist the ordered trace and history separately. Test a lost completion event with a visible ledger entry, an unresolvable transaction and truncated recording. Assert the first case reconciles, the second is unknown and the last is incomplete.
  - The stdio runner checks the published JSON and SHA-256 digests against the expected history and trace. The recorder unit test ends the stream mid-frame and checks the retained attempt and inconclusive verdict.

**Exit** requires a clean checkout demo with no external endpoint, a negative control with no crash and a checked-in expected history. Record the exact scenario revision and toolchain.

## ACK-2 Beta with controlled replay and cleanup

**M3 entry** requires ACK-1 evidence and a reviewed cleanup policy for the local runner.

- [x] **ACK-2.1** As a developer, I can replay a saved schedule with an idempotent worker.
  - Register before-commit, after-commit/before-ack and after-ack crash points, plus the no-fault control. Include an adapter template and reject unreviewed actions. Require both the OTP control and real RabbitMQ with manual acknowledgement and broker redelivery. Repeat each variant and scenario 25 times per backend. Require all 400 runs to match the [expected matrix](RFC.md#scenario-matrix) and zero silent schedule substitutions.
  - `make test-ack-beta` records the 400 matched cases and the live RabbitMQ MCP replay in `dist/ack-2-matrix.json`. `make test-ackcident` checks replay identity and rejection of an edited fixture digest on both MCP revisions. [Adapter record](adapter-template.md) · [Lab setup](../../../servers/ackcident/README.md)
- [x] **ACK-2.2** As a lab operator, I can cancel an active run or recover after the controller dies.
  - Race cancellation with commit, publication and natural completion. Terminate the controller in every active state, restart it and verify a single terminal record, no automatic redelivery across runs and removal of only resources owned by the expired lease.
  - `make test-ack-control` tests all three interrupted states, cancellation near the database commit and artifact publication, and loss of a live worker. `make test-ack-beta` also verifies that an unrelated queue survives the loss of a RabbitMQ worker lease.
- [x] **ACK-2.3** As a platform engineer, I can restrict the load a client may create.
  - Enforce worker, runtime, storage and concurrency caps. Flood with 100 launches at a fixed admission barrier, accept no more than four and reject the rest promptly. Verify duplicate request keys consume one slot and blocked starts leave no lease.
  - `make test-ack-limits` records busy responses on a 100-request burst, fills and drains the four durable slots, and exercises worker size, recording, deadline and journal limits in `dist/ack-2-limits.json`.
- [x] **ACK-2.4** As a maintainer, I can detect an instrumentation bug independently of a worker bug.
  - Mutate the simulator to skip the ledger write, duplicate a barrier and swap two event numbers. Pin tests showing each failure. Preserve bounded counters for reconciliation errors, unexpected retries, active leases and cleanup failures.
  - `make test-ack-diagnostics` verifies the physical effect count independently of the audit, rejects duplicate and swapped recorder records, and checks the aggregate counters in `dist/ack-2-diagnostics.json`.

Demonstrate reduction and export before leaving beta. Remove the unnecessary pre-commit crash from the composite fixture. Replay the minimized case against both workers and show that the exported regression catches a deliberately reverted fix. Reject a modified fixture digest.

`make test-ack-reduction` records the OTP reduction, independent counts, fixed and reverted verification and edited-digest rejection. `make test-ack-beta` repeats the reduction and replay with RabbitMQ. [Operator guide](../../../servers/ackcident/README.md)

**M4 integration** uses RabbitMQ and runs the same synthetic order through naive and idempotent workers in separate runs. Pass each history ID to [Paradox](../paradox/RFC.md) and its matching trace to [Blackbox](../blackbox/RFC.md). Verify two versus one effects, verdicts of `violated` then `satisfied`, stable logical keys, distinct attempt IDs and intact provenance. Disconnect the recorder after one commit and before redelivery. Require an inconclusive verdict on that partial history. Cross-workspace reads must fail.

## ACK-3 Release candidate under sustained load

**M5 entry** requires M4 end-to-end evidence and frozen v1 schemas. Preserve raw timing samples, versions, seed sets, resource limits and fault counts with the candidate.

- [x] **ACK-3.1** As a release engineer, I can demonstrate repeatability at the supported load.
  - Use a warm Linux lab with 4 vCPUs, 8 GiB RAM and local SSD. Run 1,000 cases per backend evenly across eight matrix cells at concurrency four. Require zero effect-count mismatches, p95 completion within five seconds, p99 within ten seconds, and all admitted cases terminal within 30 seconds. Publish cold-start timings separately.
  - The reference run completed all 2,000 cases with zero effect-count mismatches or resources left active. OTP p95 and p99 were 770 ms and 785 ms. RabbitMQ p95 and p99 were 837 ms and 864 ms. The archived report binds cold startup timings, raw samples and both build digests to source `0b3e921706f9c2fc744abaca912583976da2082398e89c378b6f2aef732bfd01`. Its SHA-256 is `115edc0c6c292898bb27551a4e2f004df847cd04497f16eeead8d51471f7affe`. [Reference workload](https://github.com/n0um3n4/alchemy/actions/runs/49052696424)
- [x] **ACK-3.2** As a site reliability engineer, I can contain a failed run without losing its evidence.
  - Soak for two hours, cycling crash points and injecting 20 controller restarts. After each restart, reconcile expired runs within 60 seconds of access returning. Require zero orphaned resources, no cross-run writes and no success report for a disrupted run missing required evidence.
  - The hosted soak completed 7,200.35 seconds and reconciled all 820 runs. Twenty controller restarts took 18 to 47 ms to reconcile, all interrupted cases with missing evidence required review, and the final audit found zero count mismatches, active leases, connections or remaining broker queues. The report SHA-256 is `068e9868763365e263089dd1dc13a7730d18de9773292a8c2d63bf3c6591902c`. [Hosted recovery evidence](https://github.com/n0um3n4/alchemy/actions/runs/49055623362)
- [ ] **ACK-3.3** As a maintainer, I can withdraw a bad candidate without repeating an experiment.
  - Canary 50 runs in an isolated CI pool before broadening to a second pool. Drill the recovery steps below and rerun the eight-cell matrix using the previous signed build. Attach the redacted transcript and an independent review.
  - The canary and second-pool matrices passed against attested packages. The `b93e969` rollback preserved all 50 histories and traces and reconciled the interrupted run in 46 ms. The independent review is pending. [Redacted withdrawal transcript](../../../planning/evidence/ack-3-withdrawal.md) · [M5 recovery evidence](../../engineering/m5-evidence.md#recovery-and-rollback)

### Promotion and recovery

At M6, publish only after suite gates and a clean canary. Stop launches immediately on ownership mismatch, leaked resources, evidence corruption or unexpected effects. Disable admission, let healthy runs drain to their deadline and cancel remaining leases. Preserve the journal and immutable artifacts. Reconcile only resources matching both the lease record and runner identity. Quarantine uncertain ownership for inspection. Restore the last compatible runner, worker and scenario bundle together. Reopen one slot after smoke testing, then expand to four. A corrected run always receives a new ID.
