# M1.2 embedded artifact storage probe

The library accepts a host-supplied workspace and owner, a trusted private database location, and an opaque artifact ID for reads. The ACKcident principal can publish v1 synthetic reservation histories and failure traces after the corresponding envelope validator accepts them. Reads verify the stored digest before releasing bytes.

The experiment uses a SQLite transaction to keep the payload, ownership, digest and quota decision atomic. The quota counts retained payload bytes. An explicit sweep releases expired payload quota in batches of at most 64 while retaining the ID as a tombstone. The format and storage choice are provisional for [ALC-002](../../docs/rfc/002-evidence.md), which proposes a metadata registry with separate files.

An owner can grant a principal in the same workspace read access to one artifact until a specified expiry. Read leases last at most 30 seconds and recheck the grant generation, expiry, and artifact digest whenever they return bytes. Revocation or renewal invalidates earlier leases across database connections.

All artifact kinds share the workspace quota and ID namespace. The probe adds tables when an existing database opens. Use a pre-change backup or a fresh synthetic database when rolling the probe back so the earlier quota check sees every stored artifact in its profile.

Each workspace defaults to 65,536 reserved artifact IDs and 65,536 grant rows. Every artifact record counts toward the ID ceiling, including a tombstone after cleanup. Every grant record counts, including expired and revoked grants. Renewing a grant updates its existing slot and advances its generation. Publication and grant creation check these ceilings in the same write transaction as the insert.

`Store::open_with_limits` sets the initial ceilings or raises them. Limits persist with the database. `Store::open` uses the stored ceilings and the payload quota supplied by the host. Reopen existing connections to use a higher ceiling. [SQLite transaction modes](https://www.sqlite.org/lang_transaction.html#deferred_immediate_and_exclusive_transactions)

The main SQLite database file defaults to a 2 GiB ceiling shared by all workspaces in that file. Each connection applies the stored ceiling in whole pages before writing schema or data. An older file above the requested ceiling returns `QuotaExceeded` and keeps its data. SQLite reports failed growth with the same error, and the failed write leaves the ID available for retry. Use the private volume's filesystem quota when you need a total disk limit that includes rollback journals, WAL files and SQLite temporary files. [SQLite page limit](https://www.sqlite.org/pragma.html#pragma_max_page_count) · [SQLite temporary files](https://www.sqlite.org/tempfiles.html)

The Paradox principal can publish a v1 reservation verdict from a history lease. Publication rechecks access, derives the verdict from the stored bytes, and writes its lineage in one transaction. The verdict shares the workspace quota and ID namespace. A read checks the original grant generation and the source history again, so revocation or expiry makes the stored verdict unavailable. The history keeps its original retention deadline.

The Blackbox principal can publish a v1 incident report with a current trace lease. Before writing the original report bytes, the store checks the declared source, actual gaps, and the committed events cited by each finding. A report read verifies its digest and repeats the trace and grant checks in the same snapshot. Grant revocation or renewal invalidates reports tied to the earlier grant.

The importer principal can publish a v1 Git diff when its base, head and complete set of changed paths match a trusted delta registered in the same workspace. The host supplies that delta. Paths in the envelope are names to compare. Reading the diff requires ownership or an explicit grant, with the same lease, expiry and quota rules as other source evidence.

The Entropy principal can publish a v1 impact report with a current lease for the declared diff ID. Suggestions must appear in the scenario list the host resolved for that workspace and diff. A report can have an empty suggestion list when the host supplies no map. Publication records the original bytes, diff grant generation and optional map revision in one transaction. Readers get the map revision alongside the bytes while the original grant and source are available. Scenario suggestions remain evidence for the host's execution policy.

Paradox, Blackbox and Entropy can grant another principal in the same workspace access to a single derived artifact. Each read checks the consumer's grant and the original producer's grant on the source in one database snapshot. A report grant conveys the report bytes. Reading the underlying evidence requires its own authorization.

Synapse can lease a failure trace and the Blackbox report that cites it after an explicit grant for each artifact. The lease holds the adapter revision supplied by the trusted host. The store records the exact v1 successful run bytes, both grant generations and the adapter revision in one transaction. A run read rechecks both Synapse grants and the report producer's source grant. Synapse can share that run record with a host while trace and report access retain their own grants.

Run `cargo test --locked -p alchemy-artifact-store-probe` for isolated database checks covering reopen, wrong scope, wrong producer, duplicate ID, expiry, digest mismatch, quota and interrupted publication. [SQLite transaction APIs in rusqlite](https://docs.rs/rusqlite/0.44.0/rusqlite/struct.Connection.html#method.transaction_with_behavior)

The embedded store covers all seven artifact kinds in the synthetic duplication profile. It uses an operator-provisioned private directory and is the accepted store for the M2 prototypes. [Qualification record](../../docs/engineering/m1-evidence.md)
