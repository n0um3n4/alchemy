# M1.2 embedded artifact storage probe

The library accepts a host-supplied workspace and owner, a trusted private database location, and an opaque artifact ID for reads. The ACKcident principal can publish v1 synthetic reservation histories and failure traces after the corresponding envelope validator accepts them. Reads verify the stored digest before releasing bytes.

The experiment uses a SQLite transaction to keep the payload, ownership, digest and quota decision atomic. The quota counts retained payload bytes. An explicit sweep releases expired payload quota in batches of at most 64 while retaining the ID as a tombstone. The format and storage choice are provisional for [ALC-002](../../docs/rfc/002-evidence.md), which proposes a metadata registry with separate files.

An owner can grant a principal in the same workspace read access to one artifact until a specified expiry. Read leases last at most 30 seconds and recheck the grant generation, expiry, and artifact digest whenever they return bytes. Revocation or renewal invalidates earlier leases across database connections.

History and trace reads use distinct grants and share the workspace quota and ID namespace. The trace tables are created when an existing probe database opens. Use a pre-change backup or a fresh synthetic database when rolling the probe back so the earlier quota check sees every stored artifact in its profile.

The Paradox principal can publish a v1 reservation verdict from a history lease. Publication rechecks access, derives the verdict from the stored bytes, and writes its lineage in one transaction. The verdict shares the workspace quota and ID namespace. A read checks the original grant generation and the source history again, so revocation or expiry makes the stored verdict unavailable. The history keeps its original retention deadline.

The Blackbox principal can publish a v1 incident report with a current trace lease. Before writing the original report bytes, the store checks the declared source, actual gaps, and the committed events cited by each finding. A report read verifies its digest and repeats the trace and grant checks in the same snapshot. Grant revocation or renewal invalidates reports tied to the earlier grant. The incident report table also opens additively, and its bytes count against the same workspace quota.

The importer principal can publish a v1 Git diff when its base, head and complete set of changed paths match a trusted delta registered in the same workspace. The host supplies that delta. Paths in the envelope are names to compare. Reading the diff requires ownership or an explicit grant, with the same lease, expiry and quota rules as other source evidence.

Run `cargo test --locked -p alchemy-artifact-store-probe` for isolated database checks covering reopen, wrong scope, wrong producer, duplicate ID, expiry, digest mismatch, quota and interrupted publication. [SQLite transaction APIs in rusqlite](https://docs.rs/rusqlite/0.44.0/rusqlite/struct.Connection.html#method.transaction_with_behavior)

M1.2 remains open for storage design review, the remaining artifact kinds and their lineage, and limits for grant metadata, tombstones and on-disk usage. The probe uses an operator-provisioned private directory and handles synthetic data only.
