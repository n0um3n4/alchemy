# Alchemy qualification copy

**Experimental. Keep this copy in a disposable Linux x86-64 lab.** The public build attestation covers `candidate-manifest.json`. That manifest binds five package archives and their contents. The separate inventory covers the whole review copy, including the source snapshot and these notes. Obtain its expected digest and the trust root independently. Final distribution and package signatures, M5 acceptance and release authorization remain outstanding.

## Changelog for the frozen candidate

The five stdio servers share the version 1 artifact contract and MCP profiles `2025-11-25` and `2026-07-28`. The qualification build includes the ACKcident restart and journal recovery changes, bounded Paradox history checks, Blackbox trace replay, Entropy snapshot comparison and Synapse lease recovery. Check the full source revision in the manifest. Read each `<product>-INSTALL.md` and `<product>-bom.cdx.json` before opening that archive. The package contains identical copies and dependency notices. The corresponding Git snapshot is in `alchemy-source.tar`.

## Migration rehearsal

1. Keep application state outside the installation. Record the current executable, contract and state revisions. Preserve a verified recovery set with its journals, database and indexes. Stop admission and drain pending work. Record unresolved request keys before switching.
2. Install into a new private directory. Use fresh disposable databases for the installation tests. Keep the ACKcident lab and the Synapse queue separate. Use only the registered synthetic workflow and private sockets. Keep optional adapters disabled.
3. For a Synapse upgrade from the frozen M4 beta schema, apply `priv/leases.sql`, `priv/effects.sql`, then `priv/diagnostics.sql` in the disposable upgrade lab. Compare grants with a fresh `priv/submissions.sql` install. Retain the old reader and the original ledger. Treat an unknown starting schema as a blocker.
4. Verify both client profiles, a missing reference and a completed operation. Compare expected durable counts before cutover. Keep old readers and indexes until both mixed-version directions and rollback have passed. Never resubmit a mutation to migrate it.

## Known limitations

The Elixir tools require host OTP and Elixir. The ACKcident worker and Synapse depend on PostgreSQL. Blackbox needs the SQLite command-line tool. Model weights are excluded. The Postgrex 0.22.4 advisory in the frozen ACKcident and Synapse inventories awaits independent disposition. Synapse capacity qualification and the second-person install check remain open. No production support window has started.

## Rollback and removal

Stop calls, isolate affected resources and preserve redacted evidence. Reconcile pending keys against durable effects before any retry. Use a previous component alone only with a tested compatibility record. Otherwise restore the complete verified prior set and its compatible state. Keep the services disabled if no safe recovery set exists. An ACKcident controller withdrawal alone does not establish suite rollback.

Check the original ledgers, a negative control, an idempotent replay and mixed-version reads before restoring traffic. Escalate missing records to the recovery owner. For uninstall, stop the processes and remove only the unpacked installation. Verify that the external evidence and durable run counts remain unchanged.
