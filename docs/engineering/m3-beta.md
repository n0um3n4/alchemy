# M3 beta evidence

## Restore and upgrade

`make test-m3-upgrade` uses synthetic records and the PostgreSQL ledger schema from the M2 baseline `632fcb2db4fc5de67385ee27ee08bd34fe1f0222ae9f9689458b55a459146192`. It reads the prototype reservation history, a trace snapshot with the earlier report layout, and a source index without extractor or mapping revisions. It restores copies of the SQLite stores and a PostgreSQL dump to a second disposable cluster on a private Unix socket.

The ACKcident journal migrates from unversioned M2 to revision 3 with both attempts and evidence references intact. A reader observed the original count while a second process held an uncommitted write. After killing that process, backup and restore preserved the old count. The beta reports `unsupported_schema` for a later journal version and Paradox reports the same code for a later history major. Blackbox retains one attributable finding and Entropy retains the original source reference.

The restored PostgreSQL lab preserved two independent ACKcident effects and one acknowledged delivery. A new run with the fixed worker recorded one effect. After additive Synapse migrations, the original run and both historical events were readable and the diagnostic migration could be reapplied. The output is `dist/m3-upgrade.json`. Entropy and Blackbox separately exercise interrupted index and trace publication through `make test-entropy test-blackbox-recovery`.

Stop writers and back up private state before migration. To roll back ACKcident, pair the earlier binary with the matching pre-upgrade journal and lab records. Preserve the newer snapshot separately for reconciliation. Synapse's additive migrations can remain through rollback after the workers drain. [ACKcident operations](../../servers/ackcident/README.md) · [Synapse operations](../../elixir/synapse/README.md)
