# ADR ALC-002 • Keep authority outside model-generated input

**Status** Accepted at M1 for host-owned prototypes. **Review roles** Platform owner and independent reviewer. [Qualification record](../engineering/m1-evidence.md)

## Context

An incident payload or a repository can contain misleading instructions. The lab can intentionally stop a worker. A model may propose a scenario or explain evidence, but a hallucinated path or operator identity cannot grant authority.

## Decision

Start with local stdio under a configured owner. Resolve references in a scoped registry. Register exact adapters and capabilities outside prompts. Allow only enumerated operations with deadlines, resource limits and verified ownership. Run labs in disposable environments. Require an approved scenario and explicit host authorization before any experiment. Use synthetic data in this repository, demos, release tests and model-facing examples.

## Alternatives and tradeoffs

Passing arbitrary commands or endpoints would shorten demo setup and hamper reliable isolation. A universal read-only policy would prevent testing and workflow scheduling. Narrow adapter grants require registration, revocation and auditing. Preserve a negative test for every new capability. Reopen before accepting remote clients, production targets, untrusted tenants or hosted models.

## Embedded storage recommendation

Use one private SQLite database for the [synthetic probe](../../probes/artifact-store/README.md). Keeping bytes and lineage together gives publication and quota admission a single commit boundary. The store checks grant generations within that boundary and reserves old IDs after their payloads expire.

Separate artifact files and a catalog support independently managed payload storage. Their publication protocol needs to reconcile files left after an interrupted catalog commit. The embedded profile has a database size ceiling and a filesystem budget for auxiliary files. Use the embedded profile for the M2 prototypes under the accepted [evidence RFC](../rfc/002-evidence.md).
