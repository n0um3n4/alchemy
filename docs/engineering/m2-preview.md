# Alchemy experimental developer preview

The M2 preview contains five independently runnable MCP servers for synthetic
workloads. Each product has its own setup and verification commands.

| Prototype | What the acceptance run verified | Setup and evidence |
|---|---|---|
| ACKcident | The naive retry committed twice after a post-commit worker exit. The idempotent retry committed once. The blocked audit produced an unknown attempt. | [Setup](../../servers/ackcident/README.md) · `make test-ackcident` · `dist/ack-1-wire.json` |
| Paradox | Both MCP revisions returned the exact two-attempt witness bound to the history that PostgreSQL counted twice. The partial history returned `inconclusive`. | [Setup](../../servers/paradox/README.md) · `make test-ack-par` · `dist/m2-ack-par.json` |
| Blackbox | The naive trace produced a duplicate finding citing both commits. The corrected trace produced zero findings. The offline import and redaction controls passed. | [Setup](../../elixir/blackbox/README.md) · `make test-blackbox` · `dist/bbx-1-wire.json` |
| Entropy | Both source revisions matched the 40 resolved references and 20 unresolved cases in the oracle. Three isolated imports made zero subprocess or network calls. | [Setup](../../servers/entropy/README.md) · `make test-entropy` · `dist/ent-1-wire.json` |
| Synapse | Reconnect and duplicate submissions preserved one durable run. One of 100 contenders reserved the single slot. Reverse completion produced one ordered join. All 500 cancellation schedules preserved one terminal outcome and zero late dispatches. | [Setup](../../elixir/synapse/README.md) · `make test-synapse` · `dist/syn-1-wire.json` |

M2.1 uses two live stdio processes and one disposable PostgreSQL ledger. The
report binds the naive count of two effects and one acknowledgement to
`op_1` and `op_2` in the same history. The audit-denied control preserves the
uncertain attempt and its zero acknowledgements.

M2.2 uses a fresh install directory and its own process and network namespace
for each server. Each directory contains the project's executable and, for
ACKcident, its local worker escript. The PostgreSQL workloads each create
their own socket-only cluster. The install runs discover the tools, complete
a useful call, reject an extra argument and exit cleanly after stdin closes.
They save the executable digests and wire transcripts. The other products
are absent from each install.

```sh
make deps
(cd elixir/ackcident && MIX_ENV=test mix deps.get --check-locked)
(cd elixir/blackbox && MIX_ENV=test mix deps.get --check-locked)
(cd elixir/synapse && MIX_ENV=test mix deps.get --check-locked)
make test-m2
```

The test runner needs the suite's pinned toolchains, PostgreSQL server
utilities, SQLite CLI and Linux namespaces. The five install transcripts are
under `dist/m2-installs/`. They record build identities and tool results.
GitHub CI repeats these checks with the pinned Elixir and OTP versions. The
local evidence used Rust 1.92.0, Elixir 1.18.3, OTP 27 and PostgreSQL 18.1.

## Implementation review and beta forecast

The server work spans 16 focused implementation and qualification commits.
The first ACKcident commit and the final Synapse qualification commit were
53 minutes apart. Focused engineer-hours remain unmeasured. The local
install checks spent 4.1 seconds in total after compilation. The nine
Synapse ExUnit cases, including the 500 schedules, took 12 seconds. These
times describe synthetic acceptance workloads.

| Track | Prototype scope and remaining risk | Revised M3 engineer-weeks |
|---|---|---:|
| ACK | One OTP queue profile covers the post-commit boundary. RabbitMQ redelivery and recovery across broker and database failures need a second test environment. | 6–9 |
| PAR | The deployed checker covers reservation histories. The register search and an independent oracle need bounds and witness comparison. | 5–8 |
| BBX | Offline traces and a narrow OTLP index support the fixture. Join accuracy and abstention need a broader trace and deployment corpus. | 4–7 |
| ENT | Sealed indexes cover a conservative subset of Rust and Elixir. Incremental rebuilds, parser upgrades and historical coupling need cross-generation tests. | 4–7 |
| SYN | One worker uses a static budget and deterministic doubles. Multiple leases, ambiguous side effects and isolated real inference increase qualification scope. | 7–11 |
| **Total** | | **26–42** |

The forecast adds one engineer-week to both ends of the ACK and SYN ranges
for real adapter setup and reproduction on a second runner. It keeps the
M2 workload limits and the M3 recovery criteria in the [roadmap](../../ROADMAP.md).
The five-way orchestration, signed distribution and production qualification
are later milestones.

Prototype stores are local and the PostgreSQL schemas apply to disposable
databases. Rolling back to the accepted M1 baseline means stopping these
processes and preserving their journals, indexes and transcripts.
