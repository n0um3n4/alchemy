# ADR SYN-001 • Durable ownership of agent tasks

**Status** Proposed for M1 review. Applies to SYN-1 through SYN-3.

## Context

A supervisor can restart a process. It cannot tell a replacement node whether an earlier tool call completed just before the connection failed. Model calls also consume substantial memory, and a paused worker may return after its lease expires. These hazards require separate rules for process lifetime, work ownership and external effects.

## Decision

Use temporary OTP children for individual attempts and PostgreSQL transactions for durable scheduling. A lease includes an increasing generation. Every completion checks the generation and expiry against database time. Persist the result reference, task transition and ready dependents together. A reconciler reclaims eligible work even when the original node never returns.

A provider must declare whether it is read-only, deduplicates by a stable operation key or requires manual review after ambiguous delivery. A dispatch record survives crashes. The scheduler never silently retries an ambiguous effect with no deduplication guarantee. A host-local executor owns the actual memory budget. Expiry of a database lease alone cannot free memory still occupied by a process.

## Alternatives considered

| Option | Benefit | Reason to defer |
| --- | --- | --- |
| Node-local Registry and ETS | Low latency, few dependencies | Recovery after permanent node loss needs a separate durable log and ownership protocol. |
| One elected BEAM coordinator | Simple central scheduling | Failover still needs durable task state and fencing of a former leader. |
| External workflow engine | Mature history and recovery features | Adds another deployment and its execution model before the local runtime has stable requirements. |

## Consequences and review

The database becomes a coordination dependency. During outages, new claims pause and the runtime favors safe recovery over availability. Budget database connections, measure lock waits and periodically archive terminal history outside the active claim index. Use one short transaction per state change. Never hold a transaction across inference.

Revisit this decision if two consecutive capacity reviews show database contention dominating time to dispatch after query and index tuning. Compare replacements using the same lease-expiry, duplicate-delivery, cancellation and rollback fixtures. Preserve observable run semantics across any migration.
