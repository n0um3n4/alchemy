# M1.5 proposed capability policy

The host binds each stdio connection to a workspace and principal. An operator enables the exact operation and its policy in that scope. Every evidence access checks the reference, lineage and current authorization. Default admission denies operations without a grant.

| Server | Host-authorized capability | Required input and boundary |
|---|---|---|
| ACKcident | Run a registered experiment in a disposable lab | A reviewed scenario and operator-provisioned queue and database. The host selects the backend. |
| Paradox | Read a history and check a registered model | An opaque history ID in the caller's scope with a current read grant. |
| Blackbox | Investigate a sealed local case | An opaque case ID registered by the importer. Investigation runs offline. |
| Entropy | Inspect immutable registered source and Git history | A snapshot, diff or history ID. Extraction reads static source. |
| Synapse | Submit a named bounded workflow | A pinned local profile and explicit per-tool grants. Blackbox delegation requires its own grant. |

Caller arguments carry opaque IDs and the typed operation parameters from the product contracts. Admission rejects client-supplied paths and network destinations. Deployment configuration owns dependency endpoints and lab selection. [Authority decision](../adr/002-authority.md) · [Evidence RFC](../rfc/002-evidence.md)

The artifact store probe exercises this boundary with one reservation checker. A host can enable `paradox_check` for a Paradox principal in one workspace. Admission checks the adapter, closed argument object and history lease. An admitted check can read the history while the lease remains valid. The store checks revocation again when the check reads the bytes. [Paradox RFC](../servers/paradox/RFC.md)

Run `cargo test --locked -p alchemy-artifact-store-probe capability`. The test confirms that an unregistered or disabled adapter, invalid path or destination, and an inaccessible history leave the dispatch count at zero. It also checks successful admission and post-admission revocation. Product adapter registration and isolation review remain open.
