# ADR ALC-003 • Separate execution, evidence and correctness

**Status** Proposed for M1 · **Reviewers** ACKcident, Paradox and Blackbox owners

## Context

A crashed worker may commit successfully. A successful agent run may report a dangerous bug. A missing log record may mean either missing data or an absent effect.

## Decision

Publish immutable histories and traces independently. Track tool execution state, checker verdict and diagnostic confidence in separate fields. Check safety and eventual completion separately. Inconclusive results block a required property. For the reservation case, a complete run with zero effects can satisfy at-most-once yet fail the business requirement of exactly one reservation after recovery.

Generate replay configurations from observed boundaries and reviewed scenarios. Limit reproducibility claims to the controlled schedule. Preserve the original evidence on reanalysis and create a new linked result.

## Consequences

A binary pass/fail dashboard is easier to build but obscures missing evidence. Sharing one mutable trace between the investigator and checker simplifies collection but makes independent reconciliation impossible. The chosen design needs more storage, cleanup and operator education. Reopen on a new model, an externally irreversible effect, or a proposal to treat absent telemetry as proof.
