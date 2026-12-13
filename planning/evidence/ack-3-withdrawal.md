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

ACK-3.3 awaits independent review of both attested packages and the withdrawal record.
