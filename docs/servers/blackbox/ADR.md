# ADR BBX-001 • Immutable evidence and explicit uncertainty

**Status** Proposed for M1 review. Applies to BBX-1 through BBX-3.

## Context

A deployment can coincide with a traffic surge. A queue can generate several attempts for one successful operation. A log collector may observe an event after downstream processing has already finished. An incident report that silently converts any of these observations into a cause is difficult to challenge.

The release must also be demonstrable without access to a customer's deployment, telemetry provider or production database.

## Decision

Build a local, immutable case snapshot from a validated source manifest. Extract only approved structured fields into a versioned index. Keep source sequence references, checksums, explicit clock uncertainty and the exact rule configuration. Compute deterministic findings from this index. Use an observation, a qualified correlation or a recorded gap for each supported question.

Treat the order of presentation separately from the order supported by evidence. A stable tie-breaker makes two reports comparable. It does not establish a causal link. An optional agent may explain a report in its own output, but cannot rewrite evidence, upgrade confidence or feed arbitrary queries into the investigator.

## Alternatives considered

| Option | Advantage | Cost for this product |
| --- | --- | --- |
| Live queries against telemetry backends | Fresh results and broad search | Requires credentials, depends on retention and complicates replay after data changes. |
| Ask a model to infer the timeline from raw logs | Flexible exploration with little initial schema work | Exposes untrusted content and gives reviewers no deterministic evidence requirement. |
| Globally sort by timestamp | Simple, fast visualization | Hides missing clock bounds, collection delays and competing event orders. |

## Consequences and review

The investigator can miss an event absent from the snapshot. Display coverage and sampling limitations with the findings. A new data format requires an explicit normalizer and fixtures. The immutable snapshot also costs disk space, so enforce quotas and purge expired material under the suite retention policy.

Revisit live ingestion only after a separate privacy and permissions review. Require any future connector to produce the same sealed, replayable input, with independent source authorization and testable deletion behavior.
