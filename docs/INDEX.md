# Alchemy design index

Use the [roadmap](../ROADMAP.md) for sequencing and each product plan for detailed acceptance criteria. RFCs describe proposed interfaces. ADRs record a choice and its costs. Only records explicitly marked accepted have been decided for the starter repository.

| Area | Proposal | Decision | Implementation plan |
|---|---|---|---|
| Process boundaries | [ALC-001](rfc/001-mcp.md) | [ALC-001](adr/001-boundaries.md) | [Suite](../ROADMAP.md) |
| Evidence and authorization | [ALC-002](rfc/002-evidence.md) | [ALC-002](adr/002-authority.md) | [Integration](operations/integration.md) |
| Release and verdict policy | [ALC-003](rfc/003-release.md) | [ALC-003](adr/003-verdicts.md) | [Production](operations/production.md) |
| ACKcident | [ACK-001](servers/ackcident/RFC.md) | [ACK-001](servers/ackcident/ADR.md) | [ACK-1–3](servers/ackcident/ROADMAP.md) |
| Paradox | [PAR-001](servers/paradox/RFC.md) | [PAR-001](servers/paradox/ADR.md) | [PAR-1–3](servers/paradox/ROADMAP.md) |
| Blackbox | [BBX-001](servers/blackbox/RFC.md) | [BBX-001](servers/blackbox/ADR.md) | [BBX-1–3](servers/blackbox/ROADMAP.md) |
| Entropy | [ENT-001](servers/entropy/RFC.md) | [ENT-001](servers/entropy/ADR.md) | [ENT-1–3](servers/entropy/ROADMAP.md) |
| Synapse | [SYN-001](servers/synapse/RFC.md) | [SYN-001](servers/synapse/ADR.md) | [SYN-1–3](servers/synapse/ROADMAP.md) |

## Engineering references

- [Rust](engineering/rust.md) and [Elixir/OTP](engineering/elixir.md)
- [Starter distribution inventory](engineering/starter-distribution.md)
- [M1 qualification record](engineering/m1-evidence.md)
- [Cross-language artifact compatibility report](engineering/artifact-compatibility.md)
- [Reservation history compatibility](engineering/history-compatibility.md)
- [Reservation verdict compatibility](engineering/verdict-compatibility.md)
- [Failure trace compatibility](engineering/trace-compatibility.md)
- [Incident report compatibility](engineering/incident-report-compatibility.md)
- [Entropy artifact compatibility](engineering/entropy-compatibility.md)
- [Synapse agent run compatibility](engineering/agent-run-compatibility.md)
- [MCP tool contract compatibility](engineering/tool-compatibility.md)
- [Request recovery probe](engineering/request-recovery.md)
- [Prototype capability policy](engineering/capabilities.md)
- [Contribution workflow](../CONTRIBUTING.md) and [agent guidance](../AGENTS.md)
- [RFC template](templates/RFC.md) and [ADR template](templates/ADR.md)
- [M5 qualification evidence](engineering/m5-evidence.md) and [offline release rehearsal](engineering/m6-rehearsal.md)
- [Safety and disclosure](../SECURITY.md) and [release evidence](operations/production.md)
- [First implementation sprint](engineering/first-sprint.md) and [offline example](../examples/duplication/README.md)
