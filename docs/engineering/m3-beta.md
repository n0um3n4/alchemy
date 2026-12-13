# M3 beta evidence

## Bounded pressure

`make test-m3-pressure` starts separate processes on Linux with disposable storage and private PostgreSQL. The Rust analysis processes run with a 256 MiB address space limit. The pressure harness sets CPU and file descriptor limits and records the kernel's resident-memory high-water mark for each observed server process. These small workloads establish behavior at the exercised limits.

| Server | Pressure control | Deadline and recovery |
|---|---|---|
| ACKcident | 100 concurrent submissions and four active experiment slots | The worker deadline and explicit cancellation reap the children. EOF drains the remaining leases. |
| Paradox | 24 requests while an isolated SQLite database holds one active check | The four-second call deadline leaves the verdict table unchanged. A fresh request produces one valid verdict. |
| Blackbox | 48 requests during a private SQLite lock and at most 16 pending | SQLite lock timeout returns `deadline`. The transport reports JSON-RPC `-32603` when its pending limit is full. Cancellation and EOF leave the original snapshot readable and no report from the interrupted request. |
| Entropy | 24 requests while a tracer delays an owned diff read | The four-second call deadline and explicit cancellation leave no new report. A fresh reader publishes normally. |
| Synapse | 16 durable queued runs and one refused submission | A new worker expires one queued run with a durable deadline event. The reconnected client cancels the other 15 and completes a replacement. |

The pressure report includes elapsed times and RSS in KiB. Rust analysis retains its single permit until the blocking call unwinds. On input EOF, a Rust server can drain a terminal deadline response for an admitted request. The exercises verify the final durable counts and check that all leases and observed workers are gone.

## Restore and upgrade

`make test-m3-upgrade` uses synthetic records and the PostgreSQL ledger schema from the M2 baseline `632fcb2db4fc5de67385ee27ee08bd34fe1f0222ae9f9689458b55a459146192`. It reads the prototype reservation history, a trace snapshot with the earlier report layout, and a source index without extractor or mapping revisions. It restores copies of the SQLite stores and a PostgreSQL dump to a second disposable cluster on a private Unix socket.

The ACKcident journal migrates from unversioned M2 to revision 3 with both attempts and evidence references intact. A reader observed the original count while a second process held an uncommitted write. After killing that process, backup and restore preserved the old count. The beta reports `unsupported_schema` for a later journal version and Paradox reports the same code for a later history major. Blackbox retains one attributable finding and Entropy retains the original source reference.

The restored PostgreSQL lab preserved two independent ACKcident effects and one acknowledged delivery. A new run with the fixed worker recorded one effect. After additive Synapse migrations, the original run and both historical events were readable and the diagnostic migration could be reapplied. The output is `dist/m3-upgrade.json`. Entropy and Blackbox separately exercise interrupted index and trace publication through `make test-entropy test-blackbox-recovery`.

Stop writers and back up private state before migration. To roll back ACKcident, pair the earlier binary with the matching pre-upgrade journal and lab records. Preserve the newer snapshot separately for reconciliation. Synapse's additive migrations can remain through rollback after the workers drain. [ACKcident operations](../../servers/ackcident/README.md) · [Synapse operations](../../elixir/synapse/README.md)
