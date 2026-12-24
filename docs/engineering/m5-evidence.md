# M5 qualification evidence

Each evidence bundle identifies its tested source and build. The suite qualification requires all five product reports and the suite review to refer to the same frozen candidate. See the [production criteria](../operations/production.md).

## Candidate review bundle

The local draft at `dist/m5-review-b93e969-v2/` contains five product records, `suite.json`, 81 report files, the withdrawal transcript and the initial security assessment. It also retains the candidate, prior and excluded package sets with their public attestations and the separately attested hosted CI manifest. The local rebuild is comparison evidence only. Raw reports and attestations stay outside Git. Independent review is pending.

**Review the [updated security assessment](m5-security-assessment.md#dependency-finding-for-review) with the draft.** The subsequent dependency scan found a Postgrex advisory in two packages.

The two local archives preserve the draft and its supplement separately. The supplement contains the latest assessment and scan, the installation replays and an isolated Postgrex compatibility experiment.

| Local archive | SHA-256 |
|---|---|
| `dist/m5-review-b93e969-v2.tar.gz` | `846a3219811d8f6f10d317df9935b993073a6704c0cbdf0e8586fc30508b805d` |
| `dist/m5-handoff-b93e969.tar.gz` | `0aafddd98a3b55cda6718c99a8e4709a7d15bf87a532d63ec524b8d6589a6331` |

Compare both archive digests before extracting into a fresh `dist/`. From the repository root, check the inventories against this record and verify the 113 draft files and 32 supplemental files.

```sh
bundle=dist/m5-review-b93e969-v2
candidate_commit=b93e969c95e491d7f59434afb0ef2c1a8a77bdbcd690c57f5c98affc010a310e
verify_inventory() (
  cd "$1" || exit 1
  printf '%s  SHA256SUMS\n' "$2" | sha256sum --check || exit 1
  sha256sum --check --quiet SHA256SUMS
)
verify_inventory "$bundle" 32a617e7150cc64956671c179299b0e97dda9a424fcfa96606fc178124f8f9e2 &&
  verify_inventory dist/m5-handoff-b93e969 4aa9d9683bfe6cde1ff10973d10f4ac53269ff36ca6ec3d4a47800c4d9c79b16
```

The suite report SHA-256 is `f7382d2c51a1b45eaaa51bd722d0f4088c1e9e8d81c63faa384965e281bce88b`. Follow the [offline verification procedure](../operations/candidate-packages.md) using a separately obtained trust root. The candidate and CI manifests passed verification with the network disabled. All five attestation checks and all five modified-archive controls agreed with the online replay. The offline report `reports/m5-provenance-b93e969/offline.json` has SHA-256 `5d33ad6c0a41599610a8b7e084efcc760ca8e5e114ca34434acbaffe7965d801`.

The two historical sets also passed signature and archive verification. Use `packages/previous` for the ACKcident drill. Keep `packages/earlier` for investigation only. [Withdrawal results](../../planning/evidence/ack-3-withdrawal.md#older-controller-and-retry-checks)

Replay the full Synapse trial records from this copy. The command reproduced the original measurements and returned status 1 with one pass, one incomplete trial and one network failure.

```sh
python3 scripts/synapse_reference/review.py "$bundle/packages/candidate" \
  "$bundle"/reports/syn-3-reference-b93e969/trial-1/result.json \
  "$bundle"/reports/syn-3-reference-b93e969-paged/trial-*/result.json
```

### Offline review of the frozen draft

Use the trusted checkout containing `scripts/review_m5.py` and the two extracted inventories above. Obtain a [separate public trust root](../operations/candidate-packages.md) and set `trusted_root` to its path outside both inputs. Use the project's Python dependencies and GitHub CLI on Linux. The replay reads the original files without starting a server or querying the advisory database.

```sh
unshare --user --map-current-user --net python3 -E -B scripts/review_m5.py \
  dist/m5-review-b93e969-v2 \
  --inventory-sha256 32a617e7150cc64956671c179299b0e97dda9a424fcfa96606fc178124f8f9e2 \
  --supplement dist/m5-handoff-b93e969 \
  --supplement-sha256 4aa9d9683bfe6cde1ff10973d10f4ac53269ff36ca6ec3d4a47800c4d9c79b16 \
  --trusted-root "$trusted_root"
```

The current draft returns **1** with a JSON report because Synapse has one of three required passes. Exit **2** means the replay failed and stdout contains no report. Exit **0** means no product check was marked blocked. Every report requires independent review. The tool never signs, accepts or promotes a candidate.

The disconnected replay checked the three signed package manifests, 15 archives, the hosted integration manifest and 153 product evidence references. The packaged integration run used all six expected executables for 60 RabbitMQ runs, two OTP runs and 30 compatibility cases. The hosted job used different bytes for the ACKcident worker, Blackbox and Synapse. Use the packaged run for comparisons against the distributed executables.

| Check | Result for the frozen packages |
|---|---|
| ACKcident capacity | Both 1,000-case matrices matched the recorded database counts. OTP p95 and p99 were 1,852 and 1,906 ms. RabbitMQ p95 and p99 were 2,155 and 2,260 ms. Eight warmups were excluded. |
| ACKcident recovery | The two-hour soak reconciled 800 completions and 20 interruptions. The prior package reconciled 2,052 runs. Both retry directions preserved the four saved keys, counts and artifact digests. [Withdrawal limits](../../planning/evidence/ack-3-withdrawal.md#older-controller-and-retry-checks) |
| Blackbox | Regenerating the held-out cases reproduced the four rule scores, 200 abstentions and 4,370 citations. Eight readers covered all 12,000 scheduled queries with 14.30 ms p95. |
| Entropy | The 30 cold and 100 warm samples measured 4.80 s and 175.35 ms p95. The replay counted 18,617 four-call waves and 5.58 ms cancellation latency. |
| Paradox | The three hosted trials covered 12,600 durable verdicts, including 300 inconclusives. The same histories in the two-core comparison retained the 180.10 ms reservation p95 failure. The two-hour soak reconciled 468,252 completed calls and 52,028 cancellations. |
| Synapse capacity | Recomputing the three full attempts preserved one incomplete trial, one pass at 1.55 ms peak round trip and one failure at 3.93 ms. The portable run and calibration do not count. |
| Installation and dependencies | The supplement matched ten installation reports and twelve reference checks. Both archived scans covered 108 dependency versions. The [Postgrex finding](m5-security-assessment.md#dependency-finding-for-review) remains open for ACKcident and Synapse. |

The four parser and state transition reports each covered one CPU hour. The replay checks durations, failure counts and digests against the recorded source comparison. A separate Git check matched all 13 Paradox input objects at `e09cd92` and all 11 Entropy objects at `e2ac3e6` against `b93e969`. The archived CPU measurements belong to those earlier revisions.

The `draft_checks` field lists the states recorded in the draft. Only the checks described here are replayed. For wire frames that the recorder retained solely by length and digest, the tool can check metadata only. The report omits message bodies, run IDs, request keys and local paths. With trust root SHA-256 `b751601b8a079b8cbacff365715fa4f4dd769f90aed105cf517debc3903fcd91`, the local report `dist/m5-b93e969-suite-replay.json` has SHA-256 `50643d9a9e2c393d050e891670f2a9db8c68eb97dae0f83cd1ad9ad3cb1a8a1e`. A wrong inventory pin returned 2 with empty stdout.

A separate rehearsal at `e76778f` installed the five frozen packages under both profiles in fresh sandboxes. All ten runs preserved owned state on uninstall. The five recovery drills used the same executables on disposable volumes and confirmed that earlier evidence stayed available. The local reports are under `dist/m5-replay-e76778f/`. The installation summary SHA-256 is `d57e142899382b71eea48a4330d986722e65e99da293b04ff6de60a8a0dae428` and the storage report SHA-256 is `094737d2e4f53735dc6d48765ff00ce93c25cac10b24f0e2602b126d215170b7`. M5.4 still requires a second person to reproduce the installation and check signatures.

### Original draft

The earlier draft at `dist/m5-review-b93e969/` contains a review record for each of the five attested packages and a suite report, `suite.json`. The records tie the package identities to the capacity, integration, recovery, installation and isolation results and retain the incomplete Synapse trials. The bundle includes 51 report files and the redacted ACKcident withdrawal transcript. [Candidate archives](https://github.com/n0um3n4/alchemy/actions/runs/49084435071)

Run `sha256sum --check SHA256SUMS` from the bundle directory to verify all 59 entries. The inventory SHA-256 is `7510c1cfcdaff83289da83e0413ecc1a0c35554b31af012dfbad866771dc68cf` and the suite report SHA-256 is `a00a7c22c58fe9a64a8a03782de21095d24a16a9c294d769f18d6a1dbe397317`. Verify the candidate archives against the pinned workflow and source commit before reviewing their results. [Package verification](../operations/candidate-packages.md)

## Performance and correctness

| Server | Observed result | Evidence |
|---|---|---|
| ACKcident | The repaired controller completed 2,000 cases across OTP and RabbitMQ with zero effect-count mismatches. RabbitMQ measured 832 ms p95 and 850 ms p99. The source-built report at `1d319f4` has SHA-256 `b3ef7a8cbc49db722b169471a0691ceb5784e6f6ddc108f7410fa839dc3f2142`. | [Reference workload](https://github.com/n0um3n4/alchemy/actions/runs/49079011640) |
| Paradox | Three trials verified 12,600 durable verdicts, including 300 inconclusives. The four-slot soak ran for 7,200.006 seconds and verified 492,678 matching verdicts and 54,742 cancellations, with atomic recovery from an interrupted publication. The parser and verdict transition campaigns each used one CPU hour and completed 772,028,672 and 142,007,296 cases respectively with zero failures. | [Reference workload](https://github.com/n0um3n4/alchemy/actions/runs/49058968535) · [Soak, fuzzing and raw evidence](https://github.com/n0um3n4/alchemy/actions/runs/49074939198) |
| Blackbox | The 1,000-case held-out corpus verified 4,370 citations and 200 ambiguous cases. The indexed reader measured 6.72 ms p95 across 12,000 pages and eight readers. | [Rule corpus](https://github.com/n0um3n4/alchemy/actions/runs/49057091550) · [Indexed capacity](https://github.com/n0um3n4/alchemy/actions/runs/49068889849) |
| Entropy | On the 5,000-file specimen, the 30 cold trials measured 4.51 s p95 and the 100 warm queries measured 149.5 ms p95. The one-hour request and parser trials passed. | [Reference workload](https://github.com/n0um3n4/alchemy/actions/runs/49058443815) · [Pressure and parser trials](https://github.com/n0um3n4/alchemy/actions/runs/49060261050) |
| Synapse | The one-host rehearsal sent 800 requests at 20 per second, recorded four busy responses and recovered all five abandoned claims within 15 seconds. A short KVM run of the attested `0853f4a` package used three separate workers and a dedicated PostgreSQL guest. It accepted 634 of 800 measured requests, completed all accepted runs, and recovered five abandoned claims. Submission p95 was 36.31 ms and dispatch p99 was 254 ms outside the outage. | [Rehearsal command](../../elixir/synapse/README.md#separate-scheduler-and-worker-processes) · [Reference topology and thresholds](../servers/synapse/RFC.md#capacity-and-release-rehearsal) · [Attested package](https://github.com/n0um3n4/alchemy/actions/runs/49076863320) |

M5.1 needs three passing Synapse reference trials and review of the collected reports against the frozen suite candidate.

### Workloads on the attested package set

The `b93e969` replays used the executables from the verified candidate manifest. The local reference runs used four logical CPUs, an 8 GiB cgroup with swap disabled and SSD scratch space. The report digests below refer to files under `dist/m5-performance-b93e969/`.

| Workload | Result | Report SHA-256 |
|---|---|---|
| ACKcident reference matrix | All 2,000 cases completed with zero effect-count mismatches. OTP measured 1.85 s p95 and 1.91 s p99. RabbitMQ measured 2.16 s p95 and 2.26 s p99. All eight cells ran 125 trials per backend. | `5e04bbf9a7c3244c43826e4bf49f0ee1229c3a20d914ecdcd7bdc8bc15766c17` |
| ACKcident restart soak | Reconciled all 20 controller restarts in 29 to 116 ms over 7,200.66 seconds. All 800 scenario cases and 20 interrupted runs matched their expected counts. Interrupted runs with incomplete evidence required review. The final audit found zero mismatches, active leases, open connections or remaining queues. | `62c8ed0e43c127bffcd7032dc57e1156b8764af732a1177dac0cbd593b1a5064` |
| Blackbox indexed capacity | Three cold imports took 7.38 to 7.53 seconds. Eight readers verified 12,000 pages at 14.30 ms p95 with 668,508 KiB peak RSS. | `5e2e0b626a85586d6fd5a8502bb2addadb78dc281e1f303926db333157221431` |
| Blackbox held-out accuracy | All 1,000 cases matched their labels. The four rules resolved 4,370 citations and abstained on all 200 ambiguous inputs. | `656e37fb06ad237c84b6e239bc7ed5ae615ca6c192bb91456de96a85fdfd8081` |
| Paradox hosted capacity | All three trials passed with 12,600 verified verdicts, including 300 expected inconclusives, plus 300 cancellations. The highest reservation p95 was 44.85 ms, register p95 was 22.62 ms and overlap p99 was 141.07 ms. Peak RSS was 20,220 KiB. [Reference replay](https://github.com/n0um3n4/alchemy/actions/runs/49149686823) | `514a0d4793d916a5d9cb716d7b7eeddb0e0a585a04f86d27d4119c16f9dbe0c6` |
| Paradox hosted soak | Over 7,200.10 seconds, 468,252 durable verdicts matched their expected outcomes, including 69,511 inconclusives. All 52,028 cancellations left zero publications. The restart discarded the three staged writes and the retry published one of each atomically. Peak RSS was 20,264 KiB. [Soak replay](https://github.com/n0um3n4/alchemy/actions/runs/49149687067) | `1e16be49d94a839532df9716db3d1cddb44f32eba451cd587107ab8e8462f464` |
| Entropy scale | The 30 cold runs measured 4.80 s p95 on the 5,000-file fixture. The 100 warm queries measured 175.35 ms p95. Peak cold RSS was 94,664 KiB. | `3c702b4c4e8607839e1c3a19968eface9bf052777b8b000caafee14c73e94690` |
| Entropy sustained pressure | Completed 18,617 four-call waves in 3,600.02 seconds and verified 18,619 sealed reports. The admission control refused all eight excess requests. Cancellation took 5.58 ms, with zero publications after stopping and 377,920 KiB peak RSS. | `852bdb8e047792b80bbd0b5cde271a6516c734822db63744372f883f5b32e3ca` |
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

The offline review recalculated the completion, recovery, timing and round-trip results from the archived measurements. It counted one passing trial and retained the network failure and earlier incomplete trial. The output `dist/m5-synapse-review-b93e969/recomputed.json` has SHA-256 `c481597eceb8786adc2bc327c43f5245b133541ecf43ae8c4b959cb7c331413f`. [Review command](../../elixir/synapse/README.md#four-guest-reference-workload)

The follow-up review checked all 38,400 submissions per completed trial, including warm-up. The two trials shared no worker or run IDs. They stopped a worker at 600,177 and 600,193 ms of measured load and requested a replacement 60,128 and 60,102 ms later, respectively. Only trial 1 passed all criteria. The reviewer rejected temporary copies with a changed start timestamp, a 128 ms restart delay or an unexpected error in place of `busy`. The original measurements remain unchanged. The report `dist/m5-synapse-review-b93e969/independence.json` has SHA-256 `d348d7f6fe2e1c72b34072d3e92de9c4067cceb202596eb9eb6ef231eed71ef9`.

The resource replay of the three archived attempts retained the incomplete trial, one pass and the 3.93 ms network failure. Both completed trials reserved CPUs 0–1 for the client, 2–7 for workers and 8–11 for PostgreSQL. The reviewer rejected synthetic changes that overlapped client and worker CPUs, overlapped database and worker CPUs, removed the swap limit or replaced peak memory with a boolean. The report `dist/m5-synapse-review-b93e969/resources.json` has SHA-256 `b6055f0e31df0a65d3c3ca88dd1bfccb1e0ac2d85b8a1732388b5ef1bda4e591`. Reproduce with the review bundle command above, keeping its relative paths.

A 40-second calibration using round-robin scheduling for the disposable QEMU main threads measured a 2.44 ms warm-up round trip. The report `dist/syn-3-realtime-calibration-1/trial-1/result.json` has SHA-256 `23d24a32150185ceaac0ea96b3a9c95005c5f606d2f49808296cf6a3397fe62a`. The reference harness retains its default scheduler. SYN-3.2 needs three passing full trials on a pool that meets the network bound.

The host check on 2026-12-23 UTC measured 14.84 GiB available against the four-guest runner's 22 GiB requirement. The repository reported zero registered self-hosted runners. [Reference runner requirements](../../elixir/synapse/README.md#four-guest-reference-workload)

## Dependency, isolation and packaging checks

The candidate security assessment ties the authority boundaries to the exact package, isolation, privilege and provenance evidence for independent review. [Candidate security assessment](m5-security-assessment.md)

The package set at `b93e969c95e491d7f59434afb0ef2c1a8a77bdbcd690c57f5c98affc010a310e` includes both stdio transport fixes. Verification matched the GitHub workflow identity and pinned source with manifest SHA-256 `394c96595f22ac9ce0d9e33dab1a78dd965d21b5a644e437939b72bc6bca0933`. Five modern MCP installation trials ran in GitHub Actions and five legacy trials ran in fresh local namespaces against the same archives. Every trial discovered and called a tool, rejected an unexpected argument, exited cleanly and preserved owned evidence during uninstall. [Attested packages and hosted installation evidence](https://github.com/n0um3n4/alchemy/actions/runs/49084435071)

The provenance trial verified the package manifest and the CI integration manifest from the same frozen commit under their respective workflow identities. The packaging policy rejected the CI signature, a mismatched source commit and a modified copy of the candidate manifest. Package verification rejected the modified copy of each of the five archives by digest. The report `dist/m5-provenance-b93e969/verification.json` has SHA-256 `335eea5e5ac4e27a7122399ef22e6933fdccd778b33e52cb31a9693bc1b7122a`. [Hosted integration attestation](https://github.com/n0um3n4/alchemy/actions/runs/49084435705) · [Provenance replay](../operations/candidate-packages.md)

A clean checkout of `b93e969` built all five packages with the pinned toolchains and locked dependencies. The new archives matched 513 published members, including every SBOM, license file and schema. Byte differences were confined to six executables. The Rust executables embed different compiler comments and checkout paths. The hosted builder used glibc 2.39 and Ubuntu GCC 13.3, and the local builder used glibc 2.42 and Debian GCC 15.2. ACKcident and Paradox also differed in their glibc symbol version sets. The escripts differed in ZIP timestamps and BEAM attributes, function tables, line data and literal pools. Their BEAM instruction chunks matched. The cross-host comparison `dist/m5-rebuild-b93e969/comparison.json` has SHA-256 `6d5d3b22eb2d097eca48ba36316c9d528b6d41ef4920e335ca24453af8dc735b`.

All five rebuilt packages installed in separate sandboxes. On MCP `2026-07-28`, each server advertised its tools, accepted a valid call, rejected a bad argument and exited cleanly. Uninstall preserved owned state. The installation report index `dist/m5-rebuild-b93e969/installation-index.json` has SHA-256 `c6ccf92297639298f9ddfbf7070eb36c6359e537a3f8f9f4c5470ee9bb3339df`. The package identities for qualification are those in the hosted attestation. [Build and installation commands](../operations/candidate-packages.md)

OSV matched six advisories on Mint 1.11.0 in the earlier archives. After updating the three Elixir locks to Mint 1.12.0, the `b93e969` scan queried 108 published versions and returned zero matches. RustSec reported zero vulnerabilities and warnings for the matching Cargo lockfile. Gitleaks scanned 212 commits through `b93e969` and found zero potential leaks. The manifest, scan outputs and verified provenance are archived under `dist/packages-49084435071/` and `dist/m5-gitleaks-b93e969.json`. [Mint release notes](https://github.com/elixir-mint/mint/releases/tag/v1.12.0) · [Repeatable advisory scan](../operations/candidate-packages.md)

The five packaged SBOMs include all versions resolved by the combined Rust release build and the pinned Hex locks. Every listed dependency has a license declaration, and the Hex checksums match the locks. The Rust SBOMs also include eight entries from the broader workspace resolution. The advisory scan covered every distinct version in the five SBOMs. The comparison report `dist/m5-recovery-b93e969/sbom-lock-comparison.json` has SHA-256 `4dc0fb28adf21eb2f042807f0d18b862be1a5c69a2ec33769814612248f2957b`.

The packaged PostgreSQL schemas granted the ACKcident observer read access to five lab tables. The worker could insert into four tables and update only the attempt and acknowledgement columns. The Synapse worker had the recorded read and write permissions on its queue tables. Each product role lacked access to the other product's tables. The audit observed no role memberships, table ownership, schema creation privileges, or grant options. Disposable controls detected an added column grant and an added grant option. The PostgreSQL 18.1 report `dist/m5-role-review-b93e969/database-roles.json` has SHA-256 `01c5f74e40076f9a910c7cde4272d19c9363436708111636e349ecedc15bf250`. [Audit replay](../operations/candidate-packages.md)

Applying the attested Synapse migrations to the frozen beta schema produced the same effective grants as a clean candidate install for all three lab roles. The migration control detected an added update grant on the Synapse event table. The upgrade report `dist/m5-upgrade-roles-b93e969/upgrade.json` binds the baseline and migration digests and has SHA-256 `ef657eee28b051bf1906b25901b7611b98f6844e9ab581352c7c514fe54e0320`. [Upgrade audit replay](../operations/candidate-packages.md)

The 2026-12-13 23:44 UTC OSV replay checked the same 108 package versions and reported zero matches. Its report `dist/m5-role-review-b93e969/candidate-advisories.json` has SHA-256 `0aeaf6fff752a5dd1074047818580c7e131f62436978502f6cd02d98f9be2685`. [Advisory scan replay](../operations/candidate-packages.md)

The 2026-12-23 05:06 UTC OSV replay checked those same 108 versions and matched [CVE-2026-139965](https://osv.dev/vulnerability/EEF-CVE-2026-139965) to Postgrex 0.22.4. The ACKcident and Synapse archive digests match the corresponding installation reports. The scan at `dist/m5-handoff-b93e969/advisory-scope.json` has SHA-256 `4ebebdb1a7d1aba3dc5c77e5bb550bec8bcd9707748f6812f6a2c14d34d322a2`. RustSec database `9e00ea569ee88c44f5560687a3992b30158dab0f` returned no findings or warnings for the frozen lockfile. Redacted Gitleaks verification passed for all 212 candidate commits.

The original review bundle retains the earlier RustSec scan at database revision `9af89d8dc6de67777f9d58b78106c8add835ea2b` and the Gitleaks metadata for comparison.

In a disposable checkout of `b93e969`, changing the two Postgrex pins to [0.23.1](https://hex.pm/packages/postgrex/0.23.1) changed only Postgrex in each lockfile. The source builds passed `make test-ack-lab test-synapse test-synapse-leases test-synapse-effects` in isolated namespaces. The supplement contains the tested diff and report digests under `postgrex-compatibility/`. The candidate still uses 0.22.4. These checks cannot qualify an upgraded package.

The suite checks exercise both MCP revisions, scoped artifact reads, redacted fixture diagnostics and explicit adapter revocation. The attested Blackbox and Synapse executables also passed direct and delegated reads of the M4 traces, a missing-event control, disabled and revoked grants, and downstream schema rejection. The tests observed zero model dispatches. The packaged delegation report `dist/m5-delegation-b93e969-packaged.json` has SHA-256 `7450625fd58070e1cada1c0bf97e3708f7339c0af89e38c9841cc7200ac85158`. M5.2 still requires the independent threat and privilege review. M5.4 requires a second person to repeat the installation and removal steps and verify the package signatures. [M4 input evidence](m4-evidence.md) · [Installation and attestation instructions](../operations/candidate-packages.md)

The follow-up delegation replay used the M4 manifest from the five-package integration run above and matched the Blackbox and Synapse executable digests against that manifest. Its report `dist/m5-role-review-b93e969/delegation.json` has SHA-256 `47927b8206f3d427b12e69463e8fefcfbae36689a484079771963f7eed84386c`.

Ten fresh installations from the attested archives exercised workspace isolation on both MCP revisions. Synapse also exercised actor isolation within one workspace. The 12 pairs of out-of-scope and missing references returned matching unavailable errors and diagnostics apart from correlation IDs. The ten malformed requests were rejected, and the exported reports had zero synthetic marker matches. The report index `dist/m5-package-isolation-b93e969/index.json` binds the results to the archive digests and has SHA-256 `0cc6c9f0a7e32b1bfbe3795a526aa1c3166886e058a4cdf2f1f53c8a09add4b9`. [Installation replay](../operations/candidate-packages.md)

A fresh clone at `e96d3a9` verified the unpacked draft and repeated the ten installations offline. Each workflow completed and retained its external state after uninstall. A separate replay followed all five packaged `INSTALL.md` guides on MCP `2026-07-28`, including Entropy's Elixir example and Blackbox's timeline lookup. The supplement records these automated checks in `index.json` and `instructions/`. Second-person verification remains open.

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

ACKcident's `b93e969` and `59e74df` packages share the same controller digest. The separate drill with the older `0853f4a` controller failed when OTP seed 15 remained active after 35,069 ms. Replaying that four-request batch between the candidate and `59e74df` preserved all four keys and effect counts in both directions. [Failure record and replay digests](../../planning/evidence/ack-3-withdrawal.md#older-controller-and-retry-checks)

The repeat Synapse outage drill used the same baseline and migration digests as the role audit. After a 60,060 ms outage it preserved one durable effect and reconciled all five keys during rollback in 3,813 ms. The report `dist/m5-upgrade-roles-b93e969/outage-replay.json` has SHA-256 `88f0b43669342023a46933a1f645151040d662c86e7ab3f454a0c765fad35ef5`.

M5.3 still needs a named owner for each response and review against the frozen build set. ACK-3.3 needs an independent review of the candidate, prior package and withdrawal transcript.
