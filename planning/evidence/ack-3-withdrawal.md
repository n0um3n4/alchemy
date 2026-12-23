# ACKcident candidate withdrawal transcript

The hosted canary completed 50 synthetic cases. The second pool used the same candidate archive, then restored the prior package on the recovery journal. It ran in a private lab with 12 eligible CPUs and an 8 GiB memory cap. [Hosted canary](https://github.com/n0um3n4/alchemy/actions/runs/49096444929)

| Package | Source | Manifest SHA-256 | ACKcident archive SHA-256 |
|---|---|---|---|
| Candidate | `b93e969` | `394c96595f22ac9ce0d9e33dab1a78dd965d21b5a644e437939b72bc6bca0933` | `2c09a5585192e1fb4c521723db5330b47ad210e3ae2ca6d2b933d091d17e569d` |
| Prior | `59e74df` | `3897798add6c6507b4c6d708f027c1d2f951ae9b2004d96b89a062f3222114d6` | `6be0ef3add684780aa3bb4187d662c1480dadfa78f8cc6a948f17002d0c3105a` |

Run names below stand in for the opaque run IDs. The table retains the MCP request IDs and the separately observed recovery checkpoints.

| Build and checkpoint | Observation |
|---|---|
| Candidate `ackcident_status` request 1226 | The saved RabbitMQ run returned `completed` with one attempt. |
| Candidate `ackcident_run` request 1227 | The interrupted RabbitMQ run returned `admitted`. |
| Withdrawal | The lab stopped the candidate controller after the journal reached `reconciling` and before evidence publication. |
| Prior `ackcident_status` request 4 | The interrupted run returned `failed` with zero published attempts. The journal recorded `needs_review`. Independently queried PostgreSQL counts showed one attempt, one acknowledgement and one effect. Cleanup and reconciliation took 46 ms. |
| Prior `ackcident_status` request 5 | The saved run returned `completed` with one attempt. Its status matched the earlier reply. All 50 saved histories and 50 traces retained their digests. |
| Prior `ackcident_run` request 6 and `ackcident_status` request 18 | The one-slot OTP smoke run went from `admitted` to `completed` with one attempt. |
| Prior rollback matrices | Each backend completed 1,000 cases, with 125 per cell. The final audit reconciled all 2,052 runs across three journals with zero mismatches, active leases, open connections or remaining queues. |

The second-pool report `dist/m5-recovery-b93e969/ack-rollback.json` has SHA-256 `566e8aff816c46efebf9e33e914d4c2cbe2cdb3b043228b4ae19fbf6216e69a7`. It binds the hosted canary report with SHA-256 `b1a0a1c1412cdc4df26adc983a9f5af1c016aa703d16ae748bebc309002b8a6f`. [Candidate archives](https://github.com/n0um3n4/alchemy/actions/runs/49084435071) · [Prior archives](https://github.com/n0um3n4/alchemy/actions/runs/49077996628) · [Replay instructions](../../servers/ackcident/README.md#candidate-withdrawal)

## Older controller and retry checks

The candidate and `59e74df` archives have different digests but contain the same controller (SHA-256 `6527730f078f833e3c20564436e33750a3d907e56407d08d53416362d3f50aba`) and lab schema. The passing drill demonstrates recovery across these packages. It cannot establish compatibility with a different controller.

An additional drill used the same hosted canary and the [earlier `0853f4a` package](https://github.com/n0um3n4/alchemy/actions/runs/49076863320) with controller SHA-256 `649744a56a35826ce0e6f039c6fbc5a11255e203001aeaa78e84ca97d81c28ff`. **Exclude this build from rollback.** It failed the OTP matrix.

| Checkpoint | Observation |
|---|---|
| Candidate requests 1366 and 1367 | The saved run was complete. The new run was admitted and the controller stopped during reconciliation. |
| Earlier controller requests 4 and 5 | Reconciliation took 32 ms. The interrupted run required review with zero published attempts despite one observed attempt, acknowledgement and effect. The saved run stayed complete and all 50 history and trace pairs retained their digests. |
| Earlier controller requests 6 and 17 | The one-slot OTP smoke run completed. |
| Earlier controller matrix | 43 OTP cases completed. After 35,069 ms the naive `worker_crash_after_commit` case with seed 15 still showed `running`. PostgreSQL recorded two attempts, one acknowledgement and two effects. The drill stopped before the remaining OTP cases and the RabbitMQ matrix. |

The [focused replay](../../servers/ackcident/README.md#retry-the-four-otp-keys-across-a-package-change) preserved the original admission order of seeds 15, 98, 42 and 48. All four completed on each of `b93e969` and `59e74df`. Retrying after switching packages in either direction returned the same four run IDs with unchanged counts and artifact digests. Changing seed 15 to the idempotent worker returned `conflict`. Both audits found zero active leases and connections. The cause of the earlier deadline miss remains unconfirmed.

| Report under `dist/m5-recovery-b93e969/` | SHA-256 |
|---|---|
| `ack-rollback-to-0853f4a.json` | `2b0add3ec63cf50de76d9848a6cdacab58fb8e45664c27051bd7f8aeb4519043` |
| `ack-keys-downgrade.json` | `76a0b610e658a3d24c9ff8ae80f3ce24414ec8e41a563bd2c077d0aba6548e77` |
| `ack-keys-upgrade.json` | `c59f469d4809f726ec37213a45fb9be06c2d9ae2360fc0c5d09ccc6dd6b93ce3` |

ACK-3.3 awaits independent review of the candidate, the `59e74df` rollback package and the withdrawal record, including the failed older build.
