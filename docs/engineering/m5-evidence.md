# M5 qualification evidence

Each evidence bundle identifies its tested source and build. The suite qualification requires all five product reports and the suite review to refer to the same frozen candidate. See the [production criteria](../operations/production.md).

## Performance and correctness

| Server | Observed result | Evidence |
|---|---|---|
| ACKcident | The repaired controller completed 2,000 cases across OTP and RabbitMQ with zero effect-count mismatches. RabbitMQ measured 832 ms p95 and 850 ms p99. The source-built report at `1d319f4` has SHA-256 `b3ef7a8cbc49db722b169471a0691ceb5784e6f6ddc108f7410fa839dc3f2142`. | [Reference workload](https://github.com/n0um3n4/alchemy/actions/runs/49079011640) |
| Paradox | Three trials verified 12,600 durable verdicts, including 300 inconclusives. The four-slot soak ran for 7,200.006 seconds and verified 492,678 matching verdicts and 54,742 cancellations, with atomic recovery from an interrupted publication. The parser and verdict transition campaigns each used one CPU hour and completed 772,028,672 and 142,007,296 cases respectively with zero failures. | [Reference workload](https://github.com/n0um3n4/alchemy/actions/runs/49058968535) · [Soak, fuzzing and raw evidence](https://github.com/n0um3n4/alchemy/actions/runs/49074939198) |
| Blackbox | The 1,000-case held-out corpus verified 4,370 citations and 200 ambiguous cases. The indexed reader measured 6.72 ms p95 across 12,000 pages and eight readers. | [Rule corpus](https://github.com/n0um3n4/alchemy/actions/runs/49057091550) · [Indexed capacity](https://github.com/n0um3n4/alchemy/actions/runs/49068889849) |
| Entropy | On the 5,000-file specimen, the 30 cold trials measured 4.51 s p95 and the 100 warm queries measured 149.5 ms p95. The one-hour request and parser trials passed. | [Reference workload](https://github.com/n0um3n4/alchemy/actions/runs/49058443815) · [Pressure and parser trials](https://github.com/n0um3n4/alchemy/actions/runs/49060261050) |
| Synapse | The one-host rehearsal sent 800 requests at 20 per second, recorded four busy responses and recovered all five abandoned claims within 15 seconds. A short KVM run of the attested `0853f4a` package used three separate workers and a dedicated PostgreSQL guest. It accepted 634 of 800 measured requests, completed all accepted runs, and recovered five abandoned claims. Submission p95 was 36.31 ms and dispatch p99 was 254 ms outside the outage. | [Rehearsal command](../../elixir/synapse/README.md#separate-scheduler-and-worker-processes) · [Reference topology and thresholds](../servers/synapse/RFC.md#capacity-and-release-rehearsal) · [Attested package](https://github.com/n0um3n4/alchemy/actions/runs/49076863320) |

M5.1 needs the three Synapse reference trials and workload evidence tied to the frozen suite candidate.

### Workloads on the attested package set

The `b93e969` replays used the executables from the verified candidate manifest. The local reference runs used four logical CPUs, an 8 GiB cgroup with swap disabled and SSD scratch space. The report digests below refer to files under `dist/m5-performance-b93e969/`.

| Workload | Result | Report SHA-256 |
|---|---|---|
| ACKcident reference matrix | All 2,000 cases completed with zero effect-count mismatches. OTP measured 1.85 s p95 and 1.91 s p99. RabbitMQ measured 2.16 s p95 and 2.26 s p99. All eight cells ran 125 trials per backend. | `5e04bbf9a7c3244c43826e4bf49f0ee1229c3a20d914ecdcd7bdc8bc15766c17` |
| Blackbox indexed capacity | Three cold imports took 7.38 to 7.53 seconds. Eight readers verified 12,000 pages at 14.30 ms p95 with 668,508 KiB peak RSS. | `5e2e0b626a85586d6fd5a8502bb2addadb78dc281e1f303926db333157221431` |
| Blackbox held-out accuracy | All 1,000 cases matched their labels. The four rules resolved 4,370 citations and abstained on all 200 ambiguous inputs. | `656e37fb06ad237c84b6e239bc7ed5ae615ca6c192bb91456de96a85fdfd8081` |
| Paradox hosted capacity | All three trials passed with 12,600 verified verdicts, including 300 expected inconclusives, plus 300 cancellations. The highest reservation p95 was 44.85 ms, register p95 was 22.62 ms and overlap p99 was 141.07 ms. Peak RSS was 20,220 KiB. [Reference replay](https://github.com/n0um3n4/alchemy/actions/runs/49149686823) | `514a0d4793d916a5d9cb716d7b7eeddb0e0a585a04f86d27d4119c16f9dbe0c6` |
| Entropy scale | The 30 cold runs measured 4.80 s p95 on the 5,000-file fixture. The 100 warm queries measured 175.35 ms p95. Peak cold RSS was 94,664 KiB. | `3c702b4c4e8607839e1c3a19968eface9bf052777b8b000caafee14c73e94690` |
| Five-server integration | All 30 RabbitMQ pairs and the OTP control agreed with the expected effect counts, verdicts and findings. The 30 compatibility combinations passed. The manifest binds both reports and the regression fixture to all five executable digests. | `f76d1fbed5094391d3d4293730569dcf17d0d5640b44731004b77a5e4a3b2ed1` |

The local Paradox comparison used four logical CPUs on two physical cores. All verdicts matched, and reservation p95 reached 180.10 ms in the first trial against a 150 ms limit. The failed campaign is archived as `par-3-two-core-lab.json` with SHA-256 `08cdaa70bd1c821aebac5f3987c4094794a7c76fe275495bc818db01c7d8c44c`.

The four recorded Paradox and Entropy fuzz workloads used the same test inputs, fixtures and locked dependencies as `b93e969`. The source comparison and its linked reports live in `fuzz-source-bindings.json` with SHA-256 `8321e7e3816b2511e1ef2183f3223761e19aaf7894e0280fc2c88abf602325d7`. [Paradox source workloads](https://github.com/n0um3n4/alchemy/actions/runs/49074939198) · [Entropy source workloads](https://github.com/n0um3n4/alchemy/actions/runs/49060261050)

### Synapse reference trials

The longer Synapse exercise at `59e74df` measured round trips up to 4.40 ms during warm-up. The client stopped after 15,301 replies when one reply had no tool result. Its measured window contained 12,901 replies, including 11,559 admissions and 1,342 busy responses. The partial report at `dist/syn-3-guest-rehearsals/reference-59e74df-bridge/trial-1/result.json` has SHA-256 `5316e52dcbdb3f3e98a526054e22385d27c715372f732c76974abb70a13c51e7`. A controlled database lock reproduced a generic internal error when all 16 stdio slots were occupied. The repaired transport returns a redacted `busy` result with backoff advice. The focused test verifies that the extra submission leaves no durable run and succeeds when retried after the slots drain, on both MCP versions. [Four-guest replay instructions](../../elixir/synapse/README.md#four-guest-reference-workload)

The `51bf195` reference attempt returned 35,997 replies including warm-up. The measured window recorded 33,541 admissions and 56 busy responses at 42.5 ms p95. A worker stopped and restarted during the trial. The stdio frontend exited at the SDK's 30-minute idle expiry for its unused protocol session, before the final ledger reconciliation. One worker's warm-up round trips reached 2.362 ms. The retained report `dist/syn-3-reference-51bf195/trial-1/result.json` has SHA-256 `5225f879b15a3cc4d95138c36de323ba4c9255a4148679b2a8162f8ece34d7f8`. The `b93e969` transport makes the stdio connection the owner of both protocol sessions. `make test-probe` checks both owner bindings. A 25 ms SDK control expired the unowned session, kept both owned sessions alive and closed them with their owner. The full trials need a pool that meets the network bound.

The short four-guest rehearsal with the attested `b93e969` archive offered 800 runs. All 789 admissions completed and 11 submissions returned `busy`. All four abandoned claims recovered within 14.95 seconds. Submission p95 was 18.66 ms, healthy dispatch p99 was 92 ms and the highest sampled round trip was 1.18 ms. The report `dist/syn-3-portable-b93e969/trial-1/result.json` has SHA-256 `45ac89306c4b228ce046c96da5dc4d67d4db0498927230e57da2f86f6f2c3fcc`.

The first full `b93e969` attempt returned all 38,400 warm-up and measured replies. In the measured window it admitted 35,981 of 36,000 submissions at 40.26 ms p95. PostgreSQL exhausted temporary disk space during the final ledger export. The failed trial report at `dist/syn-3-reference-b93e969/trial-1/result.json` has SHA-256 `c28a422bb85105ead8795704a6030e749d223c2f0f6778c26c320e2e44f6d5aa`. The revised observer reads indexed pages from the drained database and keeps event order within each run. It read a 38,400-run synthetic ledger with 537,600 events and the temporary-file limit set to zero. The full campaign uses a 512 MiB disposable SSD image and the same attested Synapse archive.

Two full trials with the paged observer reconciled every accepted run, including warm-up, and met the scheduler targets. The second trial exceeded the network bound after the worker restarted. Each trial offered 36,000 measured submissions. Its report retains queue-age and outage histograms, retries, lease recovery and memory.

| Trial | Accepted | Busy | Submit p95 | Healthy dispatch p99 | Slowest claim recovery | Peak round trip |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 35,978 | 22 | 39.29 ms | 110 ms | 14.806 s | 1.55 ms |
| 2 | 35,997 | 3 | 39.67 ms | 112 ms | 14.829 s | 3.93 ms |

The reports live under `dist/syn-3-reference-b93e969-paged/`. Their SHA-256 digests are `b52f5d48a77f29e5b105778baa1da99c484ba81bef944838d98ba70d3919dc14` and `d3c9602f95351cf742d3da3a76ce82d36cfc752785156f2c0e861cf9907a9fdd` in trial order.

A 40-second calibration using round-robin scheduling for the disposable QEMU main threads measured a 2.44 ms warm-up round trip. The report `dist/syn-3-realtime-calibration-1/trial-1/result.json` has SHA-256 `23d24a32150185ceaac0ea96b3a9c95005c5f606d2f49808296cf6a3397fe62a`. The reference harness retains its default scheduler. SYN-3.2 needs three passing full trials on a pool that meets the network bound.

## Dependency, isolation and packaging checks

The package set at `b93e969c95e491d7f59434afb0ef2c1a8a77bdbcd690c57f5c98affc010a310e` includes both stdio transport fixes. Verification matched the GitHub workflow identity and pinned source with manifest SHA-256 `394c96595f22ac9ce0d9e33dab1a78dd965d21b5a644e437939b72bc6bca0933`. Five modern MCP installation trials ran in GitHub Actions and five legacy trials ran in fresh local namespaces against the same archives. Every trial discovered and called a tool, rejected an unexpected argument, exited cleanly and preserved owned evidence during uninstall. [Attested packages and hosted installation evidence](https://github.com/n0um3n4/alchemy/actions/runs/49084435071)

OSV matched six advisories on Mint 1.11.0 in the earlier archives. After updating the three Elixir locks to Mint 1.12.0, the `b93e969` scan queried 108 published versions and returned zero matches. RustSec reported zero vulnerabilities and warnings for the matching Cargo lockfile. Gitleaks scanned 212 commits through `b93e969` and found zero potential leaks. The manifest, scan outputs and verified provenance are archived under `dist/packages-49084435071/` and `dist/m5-gitleaks-b93e969.json`. [Mint release notes](https://github.com/elixir-mint/mint/releases/tag/v1.12.0) · [Repeatable advisory scan](../operations/candidate-packages.md)

The five packaged SBOMs include all versions resolved by the combined Rust release build and the pinned Hex locks. Every listed dependency has a license declaration, and the Hex checksums match the locks. The Rust SBOMs also include eight entries from the broader workspace resolution. The advisory scan covered every distinct version in the five SBOMs. The comparison report `dist/m5-recovery-b93e969/sbom-lock-comparison.json` has SHA-256 `4dc0fb28adf21eb2f042807f0d18b862be1a5c69a2ec33769814612248f2957b`.

The suite checks exercise both MCP revisions, scoped artifact reads, redacted fixture diagnostics and explicit adapter revocation. The attested Blackbox and Synapse executables also passed direct and delegated reads of the M4 traces, a missing-event control, disabled and revoked grants, and downstream schema rejection. The tests observed zero model dispatches. The packaged delegation report `dist/m5-delegation-b93e969-packaged.json` has SHA-256 `7450625fd58070e1cada1c0bf97e3708f7339c0af89e38c9841cc7200ac85158`. M5.2 still requires the independent threat and privilege review. M5.4 requires a second person to repeat the installation and removal steps and verify the package signatures. [M4 input evidence](m4-evidence.md) · [Installation and attestation instructions](../operations/candidate-packages.md)

## Recovery and rollback

The shared drill filled isolated 2 MiB product storage and a 96 MiB PostgreSQL volume, verified a failed write left the previous evidence intact, and retried after freeing the space. All five servers recovered in at most 371 ms. Entropy additionally rejected a checksum-damaged index and restored the verified copy. The hosted report SHA-256 is `23f9f5e083811bc5bb96ab7f5244a9dcf3b0b5e7c93c82655cd54057e066ea3c`. [Hosted storage recovery](https://github.com/n0um3n4/alchemy/actions/runs/49074208173)

The same drill unpacked and exercised the attested `b93e969` archives. The recorded executable digests matched all five manifest entries. Recovery took 1,108 ms for ACKcident, 7 ms for Paradox, 613 ms for Blackbox, 4 ms for Entropy and 82 ms for Synapse. The report `dist/m5-storage-recovery-b93e969-packaged.json` has SHA-256 `c35bc27f9b3b640ec58e7580cc14dc08e727cb5b0a8b12fe3b4ab5d3236152a4`. [Replay instructions](../operations/candidate-packages.md)

ACKcident's first `1d319f4` to `59e74df` matrix attempt reached the retained-run cap. It used one journal for 50 canary runs, the interrupted run, the recovery smoke and 972 OTP matrix runs. The failed report `dist/ack-3-rollback-1d319f4-to-59e74df.json` has SHA-256 `80e19c3705ae8a3f242dc1739de3bdf245f11a5e1360d040d5173c77efb72721`. The replay guide uses a fresh journal per backend and retains the recovery journal. [Withdrawal replay](../../servers/ackcident/README.md#candidate-withdrawal)

| Server | Exercise and evidence |
|---|---|
| ACKcident | Reconciled 20 controller restarts during the two-hour recovery soak. Earlier rollback attempts encountered incomplete journals and the retained-run cap. The repaired `1d319f4` canary completed 50 cases with zero mismatches. Its report has SHA-256 `31193f3d7653c35b1e37326fffbd0e917a3a34974a6f14001df4cb751cc6f8e4`. The final `59e74df` rollback recovered the interrupted run in 32 ms, preserved all 50 histories and traces, and completed 1,000 cases per backend in separate journals. It reconciled 2,052 runs with zero count mismatches, active leases or remaining broker queues. The report at `dist/ack-3-rollback-split-1d319f4-to-59e74df.json` has SHA-256 `97552e8e818b19f5bcec490100d25aee2eb4e2a2173b62b8fc002904d23bc119`. ACK-3.3 still requires independent review of the two attested builds and the transcript. [Controller soak](https://github.com/n0um3n4/alchemy/actions/runs/49055623362) · [First-pool canary](https://github.com/n0um3n4/alchemy/actions/runs/49079799413) · [Verified prior package](https://github.com/n0um3n4/alchemy/actions/runs/49077996628) |
| Paradox | Screened 1,000 synthetic cases against the oracle, revoked access to a faulty result and recomputed with the prior checker. Stopping a staged publication left zero verdict, analysis or timing rows. The retry published exactly one of each. [Rollback procedure](../../servers/paradox/README.md) · [Atomic recovery](https://github.com/n0um3n4/alchemy/actions/runs/49074635474) |
| Blackbox | Withdrew a rule that conflated two synthetic orders. Restored both sealed reports with byte-identical digests over both MCP versions. [Recovery procedure](../../elixir/blackbox/README.md) · [Hosted drill](https://github.com/n0um3n4/alchemy/actions/runs/49074208173) |
| Entropy | Compared 40 verified edges and 20 unresolved references with the pinned parser. Quarantined the incompatible generation and restored the full reference graph in 5.14 seconds. [Hosted parser rollback](https://github.com/n0um3n4/alchemy/actions/runs/49073418495) |
| Synapse | Restored a disposable database after a 60-second outage, reconciled five request keys and verified compatible reads on the restored baseline. [Outage and rollback procedure](../../elixir/synapse/README.md) · [Hosted drill](https://github.com/n0um3n4/alchemy/actions/runs/49074208173) |

The following recovery replays use the verified `b93e969` archives. Each tested executable digest matches the manifest. Reports live under `dist/m5-recovery-b93e969/`.

| Server | Recovery result | Report SHA-256 |
|---|---|---|
| ACKcident | Passed 50 canary cases in the hosted pool and repeated the rollback against `59e74df` in a second pool with 12 eligible CPUs and an 8 GiB memory limit. Reconciled the interrupted run in 46 ms, preserved 50 histories and 50 traces, and audited 2,052 runs across the recovery journal and the two 1,000-case matrices. The audit found zero mismatches, active leases, connections or remaining queues. [Hosted canary](https://github.com/n0um3n4/alchemy/actions/runs/49096444929) | `566e8aff816c46efebf9e33e914d4c2cbe2cdb3b043228b4ae19fbf6216e69a7` |
| Paradox | All 1,000 shadow cases agreed with the oracle. The prior checker recovered the saved history in 66 ms. | `6a49dfcaec5d549980f1f60f16d7cec78ee2988ed7fb2df1c59c028798074b88` |
| Blackbox | Detected the false finding and restored both sealed cases on both MCP revisions in 2,941 ms. | `02f111bd493768ac4961e524b3e7451276f8beefd3bba9bc4febaf3cf8a42783` |
| Entropy | Quarantined the parser generation and restored the verified reference report in 8,438 ms. | `f534029ee0aa7defdbb57a8f561b00a5bc99c476b6e3e3c9647b58ba214587fe` |
| Synapse | Restored PostgreSQL after 60,047 ms. The queue drained in 849 ms with one durable effect. The prior build reconciled all five accepted keys on both MCP revisions in 4,381 ms. | `9ac485d1f584d4ba02b3f72be208c6acfb61b5868e1d5facd4866c507e6e5d87` |

M5.3 still needs a named owner for each response and review against the frozen build set. ACK-3.3 needs an independent review of the candidate, prior package and withdrawal transcript.
