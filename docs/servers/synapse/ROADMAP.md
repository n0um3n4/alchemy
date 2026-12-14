# Synapse delivery plan

Synapse runs bounded teams of local AI agents on Elixir/OTP. A developer should be able to submit a task, lose a worker node, reconnect and see which steps finished, which were retried and which need a decision. The [RFC](RFC.md) defines the behavior. The [ADR](ADR.md) explains the recovery model. All thresholds below are release targets.

## SYN-1 Prototype a supervised local run

Start in M2 after the M1 contract and synthetic fixture policy pass. Work against one worker node, a temporary PostgreSQL instance and deterministic model doubles.

- [x] **SYN-1.1** As a developer, I can submit a named workflow and poll it over stdio.
  - Capture a conformance transcript covering discovery, a valid run, an unknown profile, a second submission with the same key and a key reused with different inputs. Assert one durable run for identical requests.
- [x] **SYN-1.2** As a platform operator, I can bound agent memory and concurrency before a model starts.
  - Exercise the model selector with zero available RAM, a near fit, an exact fit and 100 simultaneous contenders for one slot. Record the reservation ledger and assert that only one launch wins.
- [x] **SYN-1.3** As a workflow author, I can delegate work and collect a typed result.
  - Run a planner with two independent children and one join. Make the children finish in reverse order. Assert stable output order, one join and rejection of cycles, excessive depth and an unauthorized tool.
- [x] **SYN-1.4** As a user, I can cancel a run that still has children.
  - Race cancellation against completion in 500 generated schedules. Require one terminal outcome, no new dispatch after cancellation commits and eventual release of all reservations.

`make test-synapse` verifies the [prototype](../../../elixir/synapse/README.md)
against dedicated disposable PostgreSQL clusters and writes both wire
transcripts and the race totals to `dist/syn-1-wire.json`. The budget test
holds the winning reservation while the other 99 contenders receive a wait
decision. Database events record reverse child completion and one join.

## SYN-2 Beta with multiple workers

M3 adds two more nodes and realistic failure conditions. Publish a repeatable setup script, an event timeline and failing seeds alongside the beta.

- [x] **SYN-2.1** As a platform operator, I can recover work after a worker disappears.
  - Stop nodes before dispatch, after dispatch and after durable completion. Force a late completion from the former owner. Assert that the current lease wins and completed steps stay complete.
  - `make test-synapse-leases` runs three independent BEAM processes against socket-only PostgreSQL and records the three takeover timelines in `dist/syn-2-leases.json`. `make test-synapse` exercises the stale completion while a replacement owns the live lease.
- [x] **SYN-2.2** As a workflow author, I can distinguish safe retries from ambiguous effects.
  - Inject timeouts before and after a synthetic destination records a request. Verify one logical effect with destination deduplication and a visible review state for an unprotected destination.
  - `make test-synapse-effects` exercises the four timeout controls against a disposable destination transaction and records the counts and MCP capability check in `dist/syn-2-effects.json`.
- [x] **SYN-2.3** As a developer, I can identify why a job is waiting without reading its prompt.
  - Check trace events for queue delay, memory pressure, model choice, attempt number and deadline. Scan logs, metrics, errors and exported artifacts for synthetic secret markers. Require zero matches.
  - `make test-synapse` holds the single model reservation, verifies both queued children and exports a redacted timeline to `dist/syn-2-diagnostics.json`. Synthetic model fields and exceptions leave zero marker matches.
- [x] **SYN-2.4** As a maintainer, I can validate a real local inference adapter.
  - Run a pinned, redistributable local model on an isolated runner. Publish its digest, context size, peak resident memory, time to first token and cancellation latency. Include a forced process exit with memory reclamation.
  - `make test-synapse-model` measures the pinned CPU child and exercises typed workflow results on both MCP revisions. It verifies cancellation, forced exit and parent loss with process exit evidence, then launches a replacement. The report is `dist/syn-2-local-model.json`.

## SYN-3 Release candidate under sustained load

At M4, enable the registered Blackbox adapter only for the suite integration fixture. Complete the following in M5. Suite GA is a separate M6 decision under the [shared roadmap](../../../ROADMAP.md).

- [x] **SYN-3.1** As a user, I can delegate a synthetic failure investigation to Blackbox.
  - Replay the M4 fixture over stdio with the adapter disabled, enabled and revoked. Check the artifact chain, denied calls, version mismatch handling and absence of raw trace content from model inputs.
  - Build both escripts and run `make test-m5-delegation M4_EVIDENCE_DIR=/path/to/integration-evidence`. The disposable test checks the archived trace digests, revocation and the downstream schema guard. It observes zero model dispatches and verifies that a trace-only marker stays out of Synapse messages and results.
- [ ] **SYN-3.2** As a platform operator, I can verify the scheduler's performance envelope.
  - Produce three independent runs of the RFC workload, including a node loss in each. Publish per-run latency histograms, queue age, retries and memory. All three must pass every threshold.
  - Both completed reference trials met the scheduler targets. One also met the round-trip bound. Recompute the archived results before counting any trial toward qualification. [M5 workload evidence](../../engineering/m5-evidence.md#synapse-reference-trials) · [Review command](../../../elixir/synapse/README.md#four-guest-reference-workload)
- [x] **SYN-3.3** As a responder, I can recover from a database outage and roll back a deployment.
  - Follow the RFC runbook from a clean environment. Record the outage timeline, lease reconciliation, compatibility checks and elapsed rollback time. Reconcile every accepted request key against the durable ledger.
  - `make test-synapse-outage M4_BETA_ROOT=/path/to/built-beta` stops the disposable PostgreSQL cluster for 60 seconds with one effect committed and one step unfinished. The local qualification run drained the queue in 822 ms, preserved one effect and reconciled all five accepted keys with the frozen beta on both MCP revisions in 4,261 ms. `dist/syn-3-outage.json` records the build digests, lease generation, outage refusal and rollback results.
