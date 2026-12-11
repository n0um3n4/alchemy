# ADR ALC-001 • Separate server processes in one repository

**Status** Accepted for the starter layout. Reassess after M2.

## Context

Users may need only a history checker. A fault-testing tool and an offline incident reader have materially different permissions. Sharing one long-lived process would increase the impact of errors.

## Decision

Build ACKcident, Paradox and Entropy as Rust executables in the root Cargo workspace. Add sibling service crates around small libraries as they become useful. Use Elixir/OTP releases for Blackbox and Synapse. Evolve the current Mix fixture project into shared contract code and add independently releasable applications during M1. The disposable OTP worker belongs to the lab bundle. Keep domain computations usable through a CLI or tests.

Treat the shared protocol and fixtures as the integration surface. Do not bind Rust and Elixir through a native extension for v1. Distribute each product separately and publish an optional suite manifest. Place changes spanning both languages in the same pull request when they are one contract migration.

## Alternatives and consequences

Separate repositories make access independent but complicate cross-language fixture review and atomic compatibility changes. A single MCP gateway simplifies configuration but requires a shared lifecycle and trust boundary. The chosen layout costs more packaging, version testing and startup work. Measure cold start, installed size and duplicate configuration during M2. Reopen if one product cannot ship independently or shared CI routinely stalls unrelated releases.
