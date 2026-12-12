# M1 qualification record

The repository maintainer accepted candidate `61d6149` for the M2 prototypes. Its clean Linux run passed `make ci` and `make test-probe`. The accepted baseline covers the two negotiated revisions, the v1 artifact and tool catalogs, the embedded local store, and the host-owned capability policy. The authority review for release remains in M5. [Candidate CI](https://github.com/n0um3n4/alchemy/actions/runs/49017815376) · [M0 corpus record](m0-evidence.md#m03-synthetic-corpus)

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

The product plans govern installation and runtime qualification in M2. Use the supported contract profiles and the reviewed synthetic corpus as inputs to those checks. [Design index](../INDEX.md) · [Roadmap](../../ROADMAP.md)
