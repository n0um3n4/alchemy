# M3 beta evidence

## Frozen beta and second runner

The frozen beta source is `a7b17a507e112633ceae30c480a4f33b238fb5619860eaef6bb8541e12838e59`. Its supported MCP revisions are `2025-11-25` and `2026-07-28` with the v1 artifact contracts. The hosted Ubuntu 24.04 job used PostgreSQL 16.16 and preserved 21 synthetic reports in its `beta-evidence` artifact. It built the five products independently and exercised each in an isolated install. The local run used PostgreSQL 18 and the same pinned source and model. [GitHub Actions run and artifact](https://github.com/n0um3n4/alchemy/actions/runs/49045254303)

| Product | Reproduced result | Report |
|---|---|---|
| ACKcident | 400 runs across OTP and RabbitMQ matched independent counts. The broker recovery retained an unrelated queue. A reduced replay reproduced the duplicate and the fixed worker recorded one effect. | `ack-2-matrix.json` |
| Paradox | The bounded register checker agreed with the permutation oracle on 10,000 seeded histories. Nine histories per MCP revision exercised independently checked witnesses and refuted stale reads. | `par-2-register.json` and the oracle output in CI |
| Blackbox | Eight deployment comparisons and seven queue fixtures exercised attribution, missing data and contradiction controls. Rule replay and interrupted import preserved stable evidence. | `bbx-2-deployment.json`, `bbx-2-queue.json`, `bbx-2-replay.json`, `bbx-2-recovery.json` |
| Entropy | The source oracle checked 40 supported and 20 unresolved references. Incremental and cold results matched over 100 commits. The suite also checked layer drift, branching and the 3/7 coupling example. | `ent-1-wire.json` and `ent-2-*.json` |
| Synapse | Replacement recovered work after 15.05 seconds before dispatch and 15.00 seconds after dispatch. The preexisting completion remained visible in the 682 ms post-completion control. | `syn-2-leases.json`, `syn-2-effects.json`, `syn-2-diagnostics.json` |

Synapse's pinned SmolLM2-135M-Instruct Q4_K_M weights have SHA-256 `2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d`. On the hosted runner the 256-token completion trial used 157,748 KiB peak RSS and produced its first token after 148.81 ms. The cancellation trial reaped its process in 5.49 ms. Forced exit and adapter loss both released the native process, and a replacement completed. These measurements use the synthetic lab profile and are beta evidence for the pinned model. [Model setup and limits](../../elixir/synapse/README.md)

## Bounded pressure

`make test-m3-pressure` starts separate processes on Linux with disposable storage and private PostgreSQL. The Rust analysis processes run with a 256 MiB address space limit. The pressure harness sets CPU and file descriptor limits and records the kernel's resident-memory high-water mark for each observed server process. These small workloads establish behavior at the exercised limits.

| Server | Pressure control | Deadline and recovery |
|---|---|---|
| ACKcident | 100 concurrent submissions and four active experiment slots | The worker deadline and explicit cancellation reap the children. EOF drains the remaining leases. |
| Paradox | 24 requests while an isolated SQLite database holds one active check | The four-second call deadline leaves the verdict table unchanged. A fresh request produces one valid verdict. |
| Blackbox | 48 requests during a private SQLite lock and at most 16 pending | SQLite lock timeout returns `deadline`. A full transport returns `busy` with backoff advice. Both outcomes have matching redacted diagnostics. Cancellation and EOF leave the original snapshot readable and no report from the interrupted request. |
| Entropy | 24 requests while a tracer delays an owned diff read | The four-second call deadline and explicit cancellation leave no new report. A fresh reader publishes normally. |
| Synapse | 16 durable queued runs and one refused submission | A new worker expires one queued run with a durable deadline event. The reconnected client cancels the other 15 and completes a replacement. |

The pressure report includes elapsed times and RSS in KiB. Rust analysis retains its single permit until the blocking call unwinds. On input EOF, a Rust server can drain a terminal deadline response for an admitted request. The exercises verify the final durable counts and check that all leases and observed workers are gone.

## Restore and upgrade

`make test-m3-upgrade` uses synthetic records and the PostgreSQL ledger schema from the M2 baseline `632fcb2db4fc5de67385ee27ee08bd34fe1f0222ae9f9689458b55a459146192`. It reads the prototype reservation history, a trace snapshot with the earlier report layout, and a source index without extractor or mapping revisions. It restores copies of the SQLite stores and a PostgreSQL dump to a second disposable cluster on a private Unix socket.

The ACKcident journal migrates from unversioned M2 to revision 3 with both attempts and evidence references intact. A reader observed the original count while a second process held an uncommitted write. After killing that process, backup and restore preserved the old count. The beta reports `unsupported_schema` for a later journal version and Paradox reports the same code for a later history major. Blackbox retains one attributable finding and Entropy retains the original source reference.

The restored PostgreSQL lab preserved two independent ACKcident effects and one acknowledged delivery. A new run with the fixed worker recorded one effect. After additive Synapse migrations, the original run and both historical events were readable and the diagnostic migration could be reapplied. The output is `dist/m3-upgrade.json`. Entropy and Blackbox separately exercise interrupted index and trace publication through `make test-entropy test-blackbox-recovery`.

Stop writers and back up private state before migration. To roll back ACKcident, pair the earlier binary with the matching pre-upgrade journal and lab records. Preserve the newer snapshot separately for reconciliation. Synapse's additive migrations can remain through rollback after the workers drain. [ACKcident operations](../../servers/ackcident/README.md) · [Synapse operations](../../elixir/synapse/README.md)
