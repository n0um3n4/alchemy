# M1.2 embedded artifact storage probe

This prototype stores the v1 synthetic reservation-history envelope. The library accepts a host-supplied workspace and owner, a trusted private database location, and an opaque artifact ID for reads. The Ackcident principal can publish history fixtures with their original bytes. The existing history checker validates the payload. Reads verify the stored digest before releasing bytes.

The experiment uses a SQLite transaction to keep the payload, ownership, digest and quota decision atomic. The quota counts retained payload bytes. An explicit sweep releases expired payload quota in batches of at most 64 while retaining the ID as a tombstone. The format and storage choice are provisional for [ALC-002](../../docs/rfc/002-evidence.md), which proposes a metadata registry with separate files.

Run `cargo test --locked -p alchemy-artifact-store-probe` for isolated database checks covering reopen, wrong scope, wrong producer, duplicate ID, expiry, digest mismatch, quota and interrupted publication. [SQLite transaction APIs in rusqlite](https://docs.rs/rusqlite/0.44.0/rusqlite/struct.Connection.html#method.transaction_with_behavior)

M1.2 remains open for review of the storage design, the remaining artifact kinds and lineage, grants and read leases, and limits for tombstone metadata and on-disk usage. The probe uses an operator-provisioned private directory and handles synthetic data only.
