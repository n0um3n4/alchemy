# ADR PAR-001 · Keep two explicit models and three verdicts

**Status** · Proposed for M1 review. [RFC](RFC.md) · [Acceptance plan](ROADMAP.md)

## Decision

Implement a direct effect-count invariant for reservations and a separate bounded search for single-register linearizability. Select the model from the validated history. Emit a conclusive result only when the model's evidence requirements hold. Keep uncertainty separate from protocol failures.

## Why this boundary matters

A second confirmed reservation cannot be erased by observing additional attempts. A seemingly stale register read can become legal when a missing write is restored. The same partial-history rule would be unsound for one of these models or discard useful evidence for the other.

## Alternatives and costs

A universal scripting interface would simplify model additions but expose execution and resource-management risks. A timestamp sort would be cheaper but can reject a valid ordering of concurrent operations. A binary timeout policy would conceal either missed defects or false alarms.

The chosen implementation limits scope and requires independent oracles. The register search can still grow exponentially. Report budget exits alongside latency and keep CI blocked on incomplete evidence. Version a new model before supporting multiple keys, compare-and-swap or general completion of pending operations. Require an independent sequential specification and regression corpus for each.
