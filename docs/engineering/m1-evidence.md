# M1 qualification candidate

Run `make ci` and `make test-probe` from the candidate checkout. Fetch the locked Elixir probe dependencies from `probes/elixir` before running the stdio checks. Export the evidence with `make fixture-inventory artifact-compat-report probe-transcripts`. The three reports under `dist/` record fixture provenance, cross-language acceptance and the verified stdio exchanges. [Setup](../../README.md#run-the-offline-example) · [CI workflow](../../.github/workflows/ci.yml)

| Story | Candidate evidence | Review references |
|---|---|---|
| M1.1 | Python and rmcp clients discover and call the Rust and Elixir probes under both MCP revisions. The subprocess checks cover unsupported revisions, malformed and split messages, cancellation, deadlines, and clean EOF. | [Stdio checks](../../probes/README.md) · [Protocol RFC](../rfc/001-mcp.md) |
| M1.2 | The embedded store binds each read to a host scope and an opaque ID. Temporary database tests cover uniform unavailable reads, duplicate IDs, edited bytes, expiry, quota, invisible partial publication and interrupted cleanup. | [Store tests](../../probes/artifact-store/README.md) · [Evidence RFC](../rfc/002-evidence.md) |
| M1.3 | The Rust and Elixir validators agree with the expected outcome for 263 accepted and 356 rejected artifact vectors. Both SDKs advertise the 21 draft tool schemas and replay 28 argument and 43 successful result examples on each revision. | [Artifact compatibility](artifact-compatibility.md) · [Tool compatibility](tool-compatibility.md) |
| M1.4 | Both probes correlate structured tool errors with redacted stderr events. The synthetic SQLite probe discards a reservation reply, restarts, replays the same effect and rejects changed input under the same key. The database contains one effect and one request record. | [Request recovery](request-recovery.md) |
| M1.5 | The capability matrix ties each product to a host grant. The synthetic Paradox authorization test refuses a disabled or unregistered adapter, paths, destinations and cross-scope evidence before dispatch and rechecks a revoked lease. | [Capability matrix](capabilities.md) · [Authority decision](../adr/002-authority.md) |

## Product contract review

| Product | Contract boundary exercised by the candidate | Design |
|---|---|---|
| ACKcident | Named scenarios and backend IDs, scoped request keys, bounded run summaries and a regression manifest. The fixture adapter returns compiled examples. | [RFC](../servers/ackcident/RFC.md) · [ADR](../servers/ackcident/ADR.md) |
| Paradox | Distinct history and verdict references, conclusive and inconclusive result shapes, and reservation and single-register history validation. The register history contract preserves the difference between valid evidence and a legal execution order. | [RFC](../servers/paradox/RFC.md) · [ADR](../servers/paradox/ADR.md) |
| Blackbox | Opaque source and report IDs, bounded timeline pages and report findings that cite events in the original trace. | [RFC](../servers/blackbox/RFC.md) · [ADR](../servers/blackbox/ADR.md) |
| Entropy | Registered diff and impact references, coverage flags, and scenario suggestions backed by a host-supplied map. | [RFC](../servers/entropy/RFC.md) · [ADR](../servers/entropy/ADR.md) |
| Synapse | Named profile submission, run polling and cancellation contracts, and a successful investigation artifact tied to authorized source and report references. | [RFC](../servers/synapse/RFC.md) · [ADR](../servers/synapse/ADR.md) |

The entry gate requires the data owner's approval of the M0.3 corpus. The protocol and product owners review the proposed decisions, schemas and both SDK transcripts for M1 exit. The authority decision calls for a platform owner and an independent reviewer. Product plans cover the installation and runtime checks for the five actual servers. [M0 record](m0-evidence.md) · [Design index](../INDEX.md) · [Roadmap](../../ROADMAP.md)
