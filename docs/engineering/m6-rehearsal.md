# Offline release rehearsal

**Preparation only, 2026-12-24 UTC.** M5 remains open. No package was signed for release, deployed to an operator pool or published. The [M5 record](m5-evidence.md) tracks the outstanding trials and independent reviews.

## M5.4 and M6.2 distribution

The [offline transfer procedure](../operations/candidate-packages.md#offline-distribution-rehearsal) used the frozen build `b93e969c95e491d7f59434afb0ef2c1a8a77bdbcd690c57f5c98affc010a310e`. Two assemblies produced the same inventory. The build attestation verified offline against the package workflow and source. A fresh copy contained exactly 19 files plus the checksum list. The source archive contained 316 files. A changed Entropy SBOM in a disposable copy failed verification.

| Local evidence | SHA-256 |
|---|---|
| `dist/m6-rehearsal-b93e969/candidate-manifest.json` | `394c96595f22ac9ce0d9e33dab1a78dd965d21b5a644e437939b72bc6bca0933` |
| `dist/m6-rehearsal-b93e969/SHA256SUMS` | `b95deec3d29787e538bc221ecb185886206ff173821b87bbc82a303808dce41a` |
| `dist/m6-rehearsal-b93e969/alchemy-source.tar` | `b85eefef93d3025bfe4a8a24127074be900c129f48d8409289d7c315e7412b62` |
| `dist/m6-install-replay-b93e969/summary.json` | `6f39352948dbd71c70bbc28c89d54e315fb219c302c414f76fd2a33b0905d639` |

All five servers passed separate installs on MCP `2025-11-25` and `2026-07-28`. The ten transcripts cover discovery, useful and malformed calls, denied references, clean exits and retained state after removal. The automated replay matched the installed executable digests and verified the inventory again after uninstall. Run IDs and timings vary between replays. A second person still needs to verify the final signatures, reproduce the setup and record any corrections. Distribution checks on a local copy leave verification of actual downloads open.

## M6.1 and M6.4 rollout decisions

`make test-canary` produced the [virtual-clock drill](../operations/rollout.md) at `dist/canary-drill.json` with SHA-256 `bceddb54987675c1197b57f4a4792659f6be94a739d960844f357dedb13b6767`. The 15 cases covered nine stops, four pauses, one incomplete observation and one continuous synthetic window. A simulated second reservation reached the incident lead and recovery owner inboxes in memory. No operator received a page. The real 24-hour run, tested recovery baseline, staffed contacts, dated calendar and escalation acknowledgements are outstanding.

## M6.3 release review

Run `make release-check` to see the remaining stories and evidence records together. Synthetic tests exercise inconsistent identity, altered reports, ambiguous fields and indirect paths. Independent review, signed evidence verification outside this repository and release authorization remain separate [production requirements](../operations/production.md#evidence-inventory-and-release-authority).
