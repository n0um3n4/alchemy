# Alchemy • Engineering roadmap

**Target release** 1.0.0 · **License** The Unlicense · **Status** experimental beta · **Primary platform** Linux x86-64

Build five independently installable Model Context Protocol servers. Start with one question a reviewer can reproduce in minutes. Can the same order reserve stock twice if its worker dies just after a database commit? The answer must be verifiable with or without an AI model.

## What ships

| Server | Core | Job | First stable scope |
|---|---|---|---|
| [ACKcident](docs/servers/ackcident/ROADMAP.md) | Rust + Elixir demo | Exercise retry boundaries | An OTP control queue and real RabbitMQ, PostgreSQL effects, controlled crashes, replay, reduction and regression exports |
| [Paradox](docs/servers/paradox/ROADMAP.md) | Rust | Check an execution history | At-most-one reservation and bounded single-register linearizability with independently checkable witnesses |
| [Blackbox](docs/servers/blackbox/ROADMAP.md) | Elixir/OTP | Investigate recorded incidents | Offline trace, deployment and queue evidence, uncertainty and attributable findings |
| [Entropy](docs/servers/entropy/ROADMAP.md) | Rust | Explain change impact | Rust and Elixir source graphs, cycles, architectural drift and historical coupling from immutable inputs |
| [Synapse](docs/servers/synapse/ROADMAP.md) | Elixir/OTP | Schedule bounded agent work | Durable multi-worker workflows, model budgets, cancellation, lease recovery and an opt-in Blackbox adapter |

The suite distribution contains five binaries or OTP releases, a compatibility manifest, examples, verification commands and operator guides. Each server must run on its own with its documented external dependencies. A common artifact contract connects them. A central gateway is unnecessary for v1.

**Scope boundary.** Production means an operator can deploy, observe, update, recover and support these workloads within published limits. V1 targets local stdio clients, single-organization installations and a private worker network for Synapse. ACKcident uses disposable labs. A public HTTP service, arbitrary target injection, multi-tenant SaaS, general deterministic simulation, arbitrary protocol proofs and unrestricted agents each need a separate design and qualification cycle.

## Schedule and sequencing

Estimates use focused engineer-weeks of 35 hours and include implementation, review, documentation and tests. Treat them as planning ranges. Re-estimate with measured throughput after M1 and each product prototype. Qualifying all five servers is a substantially larger project than the first portfolio demo.

| Gate | Owner role | Work that closes the gate | Effort |
|---|---|---|---:|
| M0 | Maintainer | Reproducible builds, contributor workflow, evidence policy | 2–3 |
| M1 | Protocol lead | Compatible transports, registry and contract kit working in both languages | 4–6 |
| M2 | Five product owners | Five narrow, separately runnable MCP prototypes | 15–25 |
| M3 | Five product owners | Five betas with bounded failure handling and real adapters | 26–42 |
| M4 | Integration lead | One reproducible five-server acceptance suite and compatibility matrix | 4–7 |
| M5 | Reliability lead | Five qualified release candidates, operational and security drills | 14–22 |
| M6 | Release lead | Signed production distribution, controlled rollout and support handoff | 3–5 |
| **Total** | | **Aggregate effort, including all five product tracks** | **68–110** |

One person can fill several roles. Arrange an independent review for security boundaries and final release. Product estimates below are included in M2 and M3. M5 includes per-server qualification and shared work.

| Workstream | Prototype | Beta | Start when |
|---|---:|---:|---|
| ACK | 3–5 | 6–9 | M1 plus local lab provisioning design |
| PAR | 2–4 | 5–8 | M1 plus reviewed history semantics, using fixtures before ACK is live |
| BBX | 3–5 | 4–7 | M1 plus reviewed trace semantics |
| ENT | 3–5 | 4–7 | M1 plus immutable source fixture |
| SYN | 4–6 | 7–11 | M1 plus scheduler and capability policy review |

**Solo route.** Ship an early developer preview of ACK-1 + PAR-1 after M1. Show a failing order and preserve its witness. Add BBX-1 to explain what happened, ENT-1 to select the relevant test and SYN-1 to coordinate a bounded workflow. A product may begin its beta after its own prototype passes. M2 and M3 are suite checkpoints, so an unfinished sibling need not idle another team. Reserve M4 for integration across five real processes. A failed candidate blocks the suite release.

**How to track.** Each product plan has three milestones. The number after the product code is its local stage. For example, PAR-2 belongs to M3. Story IDs are permanent. Use short-lived local branches for work that needs isolation and split risky changes into small, buildable commits. Check a box only after the indented test or review evidence exists. Use `make status` for an aggregate view, `make next` for unblocked stories and `make backlog` to refresh the CSV. Release evidence has a separate review under [the production criteria](docs/operations/production.md).

Record maintainer acceptance alongside the verified exit evidence for each completed milestone. Merge accepted milestone changes locally and push checked `main`.

## M0 Reproduce the starting point

Entry requires a maintainer and a clean checkout. The included scaffolding is a starting point. Close these stories against the team's real CI environment.

- [x] **M0.1** As a contributor, I can build from a clean Linux runner and a second clean checkout.
  - Record tool versions, lockfiles and two successful `make check` runs. Delete local build products and repeat. Prove a failing Rust test and a failing ExUnit test each stop CI.
- [x] **M0.2** As a maintainer, I can review a small vertical change and trace its decisions.
  - Merge a sample fixture correction from a local branch after checks pass. Record its story ID, conventional commit, regression, reviewed diff and rollback note. Push main to GitHub and verify CI. Verify no direct release from a feature branch.
- [x] **M0.3** As a data owner, I can run all examples without exposing client data.
  - Approve the synthetic corpus, inventory its origins, add a redaction sentinel and a secret scan. Fail a controlled test containing a marked dummy value in a log, snapshot or artifact.
- [x] **M0.4** As a release owner, I can identify what we distribute.
  - Record Unlicense metadata, inspect resolved dependency licenses, separate model rights from code rights and verify that build caches, sample secrets and model weights are absent from the distribution.

**Exit** A reviewed build log, test-failure demonstration, data inventory and license report. See the [M0 qualification record](docs/engineering/m0-evidence.md).

## M1 Establish a shared protocol

Entry requires M0. Use the [suite RFCs](docs/INDEX.md) to resolve interface changes before generating bindings.

- [x] **M1.1** As a client author, I can discover and call one test tool in both languages.
  - Exercise both agreed MCP versions with two independent clients. Replay unsupported version, malformed call, partial input, EOF, cancellation and request timeout. Verify stdout contains protocol messages only.
- [x] **M1.2** As a server developer, I can read or write an owned artifact without accepting a client path.
  - Build the scoped store and validators. Test a wrong owner, duplicate ID, edited digest, expired reference, quota exhaustion, partial write and interrupted cleanup. Reject every invalid read without disclosing object existence.
- [x] **M1.3** As a schema maintainer, I can detect incompatible releases.
  - Review each product RFC and ADR. Pin tool names and schemas, generate a compatibility report from Rust and Elixir, and require identical outcomes over at least 25 valid and 25 invalid vectors per supported artifact kind.
- [x] **M1.4** As a developer, I can diagnose a failed operation without logging its input.
  - Implement common error codes, bounded summaries, request keys, correlation IDs and a redacted event exporter. Repeat one request after a lost response and one after a changed payload. Assert one effect and one conflict respectively.
- [x] **M1.5** As a platform operator, I can deny a dangerous capability by default.
  - Publish an explicit capability matrix. Verify unregistered adapters, arbitrary paths, unapproved network destinations and cross-scope access are rejected before scheduling any work.

**Exit** Approve versioned schemas and wire transcripts from both SDKs. The bundled duplication profile covers only one use case. Expand it to all accepted tools and examples before closing M1. See the [M1 qualification record](docs/engineering/m1-evidence.md).

## M2 Deliver a prototype of each server

Entry requires M1. Run the five stage-one plans in parallel or in the solo order above.

- [x] **M2.1** As a reviewer, I can reproduce the original bug through ACK-1 and PAR-1.
  - Preserve the actual call transcript, raw synthetic database counts and a two-attempt witness. Show that an unknown outcome produces an inconclusive result when no duplicate is proven.
  - `make test-ack-par` runs the live PostgreSQL handoff on both MCP revisions and writes the calls, independent counts, witness and inconclusive control to `dist/m2-ack-par.json`. [Verification](servers/paradox/README.md)
- [x] **M2.2** As a developer, I can install just the server I need.
  - In five fresh sandboxes, run each prototype with its own prerequisites, discover its tools, call one useful tool, handle a bad argument and stop the process. Verify no sibling process is required.
- [x] **M2.3** As a project lead, I can tell whether the remaining scope fits the budget.
  - Review ACK-1, PAR-1, BBX-1, ENT-1 and SYN-1 evidence. Record effort consumed, top risks, scope changes and revised estimates. Publish a preview clearly labeled experimental.

**Exit** Five prototype transcripts and five independently exercised products. See the [experimental preview and M2 evidence](docs/engineering/m2-preview.md).

## M3 Test realistic failure and recovery

Complete every stage-two product plan. Use a dedicated runner pool with resource quotas for integration tests.

- [x] **M3.1** As an operator, I can see how every server reacts to pressure.
  - Run controlled overload, disconnect, timeout and cancellation cases per product. Preserve the failure code, maximum resource use, queued count and recovery record. Require bounded admission and zero work left without an owner.
  - `make test-m3-pressure` records admission, process RSS, timeout and recovery for all five betas in `dist/m3-pressure.json`. [Pressure evidence](docs/engineering/m3-beta.md)
- [x] **M3.2** As a maintainer, I can upgrade a beta without silently changing the evidence.
  - Read old fixture revisions, surface an unsupported new major version and verify interrupted writes stay invisible. Perform a backup and restore using a disposable lab.
  - `make test-m3-upgrade` restores M2 records in a fresh lab, verifies a killed transaction stayed invisible and rejects unsupported journal and history versions. [Upgrade evidence](docs/engineering/m3-beta.md)
- [x] **M3.3** As a beta user, I can distinguish each supported claim from its limits.
  - Publish the ACK-2 adapter matrix, PAR-2 oracle comparison, BBX-2 rule corpus, ENT-2 accuracy report and SYN-2 node-loss results. Reproduce them from a fresh install on a second runner.
  - All five beta workloads passed on a fresh Ubuntu runner. Its independently installed processes and 21 reports bind the frozen beta source to the measured results. [Beta evidence](docs/engineering/m3-beta.md)

**Exit** Five installable betas. The [beta evidence](docs/engineering/m3-beta.md) records the frozen source, contracts and model. New incompatible changes restart affected qualification.

## M4 Integrate the five servers

Entry requires all five betas. Use the [acceptance scenario](docs/operations/integration.md). Run real MCP processes with the synthetic inventory application and an explicitly enabled adapter.

- [x] **M4.1** As a reviewer, I can follow a source change through to a checked failure.
  - Change `Inventory.Store`. Verify ENT suggests the worker test, ACK records a post-commit crash, PAR reports the duplicated effect, and BBX cites two events when invoked both directly and through SYN.
- [x] **M4.2** As a developer, I can demonstrate the fix without changing the question.
  - Replay with the idempotent worker. Require exactly one durable effect, a satisfied safety property, successful completion and no duplicate finding. Repeat each variant 30 times in clean namespaces with zero discrepancies.
- [x] **M4.3** As a skeptical reviewer, I can distinguish an inconclusive result from success.
  - Remove final observations, revoke an adapter, expire a reference, send a known incompatible schema and corrupt a manifest. Verify documented failure responses and no unexpected downstream calls.
- [x] **M4.4** As an integrator, I can mix supported releases.
  - Exercise candidate/candidate and both directions against the previous supported contract. Record per-client, per-server results and upgrade order. For first release use a frozen beta baseline. Save a complete evidence chain and a regression fixture.
  - All 30 combinations passed at the tested candidate. The manifest attestation and the archived trial, matrix and regression digests verified. [Acceptance evidence](docs/engineering/m4-evidence.md#acceptance)

**Exit** A replayable integration report binds all five build digests and the tested contract versions. See the [integration evidence](docs/engineering/m4-evidence.md).

## M5 Qualify the release candidates

Entry requires M4. Finish ACK-3, PAR-3, BBX-3, ENT-3 and SYN-3, including their individual benchmark and recovery criteria.

- [ ] **M5.1** As a reliability lead, I can defend the published capacity limits.
  - Archive raw timings, error counts, cancellations, memory, hardware, seeds and trial counts. Block any candidate missing its specified threshold, including correctness and abstention requirements.
- [ ] **M5.2** As a security reviewer, I can verify isolation, provenance and least privilege.
  - Complete the threat review, dependency and secret scans, SBOM, artifact signing trial, redaction suite and tool authorization tests. Close blocking findings and rerun affected workloads on the exact candidate.
- [ ] **M5.3** As an on-call engineer, I can restore each service.
  - Perform database outage, disk-full, corrupted index and worker-loss exercises where applicable. Recover to a known state, verify durable records, and roll back the candidate per its runbook. Record timelines and owners.
- [ ] **M5.4** As a new user, I can launch each server from its packaged distribution.
  - Have a second person reproduce the documented setup, validate signatures, run one real client workflow and uninstall without deleting owned evidence. Capture corrections in the same release.

**Exit** Five candidate evidence bundles plus a suite report, reviewed against the same build identities. Any code fix produces a new candidate. See the [M5 qualification evidence](docs/engineering/m5-evidence.md).

## M6 Release and operate Alchemy 1.0

Entry requires M5 and a release owner who can pause the rollout.

[Offline rehearsal results](docs/engineering/m6-rehearsal.md) cover package transfers and simulated rollout decisions while M5 remains open.

- [ ] **M6.1** As an operator, I can control the rollout and halt it safely.
  - Stage signed candidates in an isolated pool and then a second approved pool. Observe a 24-hour canary with recurring synthetic workloads and verify every abort condition using a drill. Preserve the stable recovery baseline.
- [ ] **M6.2** As a user, I can verify the exact distribution and its support scope.
  - Stage the five packages, manifest, checksums, signatures, SBOMs, source, migration guide, changelog, known limitations and rollback instructions. Verify downloads in a clean environment before public promotion.
- [ ] **M6.3** As a release approver, I can audit every decision.
  - Obtain named, independent sign-off against the frozen candidate. Require `make release-check` and verification of the signed evidence outside this repository. Resolve every open blocker before promoting the same digests.
- [ ] **M6.4** As a maintainer, I know who responds after launch.
  - Record a staffed support channel, security intake, incident lead, patch and compatibility policy, maintenance calendar, and a 30-day review date. Test escalation with a simulated correctness regression.

**Exit** Promote the verified candidate to GA and publish the manifest. Confirm a clean post-release smoke run and record the release event. If it fails, withdraw the affected build and the suite endorsement, preserve evidence and return to M5.

## After 1.0

Prioritize extensions using requests and incident data. Suitable next RFCs include an authenticated remote MCP transport, a deterministic simulation backend, richer consistency models and language extractors. Keep the supported v1 contracts available through the published maintenance window.
