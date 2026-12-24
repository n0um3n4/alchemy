# Production qualification and release runbook

**Policy** A production claim attaches to a specific tested distribution, workload and support window. All values in this plan are proposed targets until measured. Passing the starter tests qualifies the example only.

## Required evidence per server

| Gate | Minimum evidence | Block when |
|---|---|---|
| contract | Both MCP profiles, two independent clients, current and prior schema vectors, startup and EOF transcripts | Incompatible operation, unannounced breaking change, invalid wire output |
| correctness | Stage-three acceptance report, reference oracle, negative controls and end-to-end run | False conclusive verdict, inconsistent business effect, lost accepted task, invented evidence or violated product threshold |
| security | Threat review, isolation, data minimization, dependency inventory, secret and vulnerability scans | Unresolved critical/high finding, leaked sentinel, unexpected privilege or unapproved dependency |
| performance | Product workloads, raw distributions, cold/warm splits and overload recovery | Threshold failure, unbounded memory, missing measurement or omitted failed run |
| recovery | Cancellation, process loss, unavailable dependency, recovery and rollback timeline | Stale write, leaked resource, silent loss or untested downgrade |
| packaging | Fresh install, provenance, signed package, SBOM, licenses, versioned guidance and uninstall test | Unverified identity, unexplained artifact difference or unsupported dependency |

Test the final optimized Rust builds and packaged OTP releases. Run format, warnings, unit, integration, property, fuzz, end-to-end, dependency, license and regression checks before promotion. Enforce code review for every changed acceptance fixture. CI must run without production credentials. Keep signing separate from untrusted builds. The starter CI implements a subset. Add the remaining checks with the corresponding features before recording approvals.

## Product-specific qualification

Use the exact workloads and limits in the linked plans and RFCs. Report each independently. A favorable suite average cannot mask a failure.

| Product | One decisive check | Full qualification |
|---|---|---|
| ACKcident | Both broker modes, zero effect-count mismatches over 1,000 cases per backend | [ACK-3](../servers/ackcident/ROADMAP.md) |
| Paradox | Resolve small histories against an independent oracle. Budget exhaustion never yields proof. | [PAR-3](../servers/paradox/ROADMAP.md) and [workloads](../servers/paradox/RFC.md) |
| Blackbox | Per-rule precision at least 95%, recall at least 90%, resolvable evidence for every finding | [BBX-3](../servers/blackbox/ROADMAP.md) and [corpus](../servers/blackbox/RFC.md) |
| Entropy | 5,000-file fixture, cold p95 ≤ 15 s, warm p95 ≤ 250 ms at stated query bounds | [ENT-3](../servers/entropy/ROADMAP.md) |
| Synapse | Three 30-minute trials with node loss and no lost accepted jobs, stale commits or duplicate committed results | [SYN-3](../servers/synapse/ROADMAP.md) and [load model](../servers/synapse/RFC.md) |

Collect revision, bounds and workload hashes, hardware, process limits, tuning, warm-up, seeds, completed count, rejections, cancellations, errors, p50/p95/p99 and peak memory. State quantile method and sample size. Archive raw measurements before calculating summaries. Keep adverse outliers and retry counts visible. Change thresholds only through a reviewed RFC before rerunning the affected campaign.

## Operating and responding

Use the [rollout and support rehearsal](rollout.md) to exercise these decisions locally with `make test-canary`. Use the [offline distribution rehearsal](candidate-packages.md#offline-distribution-rehearsal) to verify the transfer and repeat installation before the independent review.

Use bounded-cardinality metrics for request rate, latency by tool, admission refusals, in-flight work, queue age, saturated resources, cleanup failures, expired leases, inconclusive verdicts and unavailable evidence. Keep work IDs in redacted diagnostic logs. Define a health probe, readiness condition, drain method and operator override for each package. Publish job and artifact retention separately. Test deletion under restart.

During a 24-hour two-pool canary run an approved synthetic smoke workflow at least every five minutes. Pause on two consecutive unexpected smoke failures, a product threshold breach, or incomplete telemetry for ten minutes. Stop immediately on a correctness regression, ownership breach, secret exposure, evidence mismatch or unexplained destructive effect. Disable admission, preserve the relevant synthetic evidence, revoke the affected grant, isolate resources and page the named owner. Production users control rollout into their own environments.

Rollback requires a tested combination of binaries, schema readers, profiles and indexes. Drain safe operations to deadline. Reconcile accepted mutations before retries. Recover durable state from a verified compatible snapshot and journal. Compare ledgers and report every unreconciled operation. Preserve prior artifacts when reanalyzing. Run the negative control, an idempotent replay and a mixed-version check before restoring traffic. If safe rollback is impossible, keep the service disabled and issue a recovery advisory.

## Evidence inventory and release authority

Keep raw logs and signature material outside Git. Stage only redacted reports in `planning/evidence/`. For each of `ackcident`, `paradox`, `blackbox`, `entropy`, `synapse` and `suite` create a lowercase `<component>.json`. The preflight expects these fields.

| Key | Value |
|---|---|
| `component`, `status` | Exact component name, and `approved` after review |
| `commit` | Full 40- or 64-character lowercase Git hash of the same frozen source for all six manifests |
| `build_sha256` | Lowercase 64-character digest of the component package or the suite distribution manifest |
| `owner`, `reviewer`, `approved_utc` | Distinct accountable identities and an ISO 8601 timestamp with UTC offset |
| `checks` | An object indexed by the exact gate names below |
| `packages` | On the suite only, a map from each server name to its candidate SHA-256 |

Each product uses exactly `contract`, `correctness`, `security`, `performance`, `recovery` and `packaging`. The suite uses `integration`, `canary`, `compatibility`, `support` and `approval`. Each entry holds `result` equal to `pass`, a relative `report` path under the evidence directory and the file's `sha256`. Keep summaries between 1 byte and 1 MiB. Reference archived test runs and signed provenance from the reports. The preflight checks local structure and hashes only. Human reviewers must inspect results. Protected automation must verify package contents, source binding, signatures, authorized identities and provenance independently.

Use `make status` for the fraction of stories completed. Run `make release-check` during preparation to see all open story IDs and the first blocker for each evidence record together. Manifest fields must be unique. Report paths must be relative, with no parent traversal or symbolic links. Supply the evidence directory itself as a real directory.

**Final order**

1. Freeze the candidate commit and keep subsequent evidence bookkeeping separate. Resolve all product blockers, assign support roles and obtain the external decisions.
2. Prepare the M6.3 checkbox as part of the release review once evidence is assembled. Run `make backlog`, `make ci` and `make release-check` against that proposed change. Leave it open if any check fails.
3. Protected automation verifies signatures and independent approval against the frozen commit and exact digests. Publish only after it succeeds and a release lead authorizes promotion. The Makefile never signs or publishes.
4. Record the release event, repeat smoke checks from published downloads and schedule the 30-day review. Track severe incidents immediately, assign a triage owner within one business day, review dependency alerts weekly and rehearse recovery quarterly.
