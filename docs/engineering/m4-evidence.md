# M4 integration evidence

`make test-m4` ran the synthetic inventory change in 30 fresh RabbitMQ trial scopes and one OTP control. Each scope starts with a naive execution and replays its saved schedule with the idempotent worker. The run used optimized Rust binaries and independently launched Elixir escripts. The benchmark inputs, broker, database and processes are disposable.

| Input | Durable effects per execution | Completed deliveries per execution | Paradox | Blackbox directly and through Synapse |
|---|---:|---:|---|---|
| Naive worker | 2 | 1 | `violated` with both attempted operations | One finding citing commit events 1 and 4 |
| Idempotent replay | 1 | 1 | `satisfied` | Zero duplicate findings |

All 60 broker executions and two OTP executions matched independent PostgreSQL counts. Entropy cited the path from `Inventory.Worker` to the changed `Inventory.Store`, retained partial coverage and suggested the approved post-commit crash scenario only on the mapped diff. Each delegated report matched its direct report, and the Synapse artifact retained both the source and report references.

The controls left one observed commit and removed the final history observation. Paradox returned `inconclusive`. Revoking the Blackbox grant prevented a new Synapse row and dispatch. Blackbox rejected an expired trace. Paradox rejected an unsupported history major, and ACKcident rejected an edited regression manifest before admission. `make test-synapse-blackbox` separately checks the disabled adapter and rejects an incompatible downstream tool schema before making the call.

## Mixed releases

The frozen beta source was `a7b17a507e112633ceae30c480a4f33b238fb5619860eaef6bb8541e12838e59`. `make test-m4-compat M4_BETA_ROOT=/path/to/built-beta` ran each release's client and pinned contracts against independent server installations. Both MCP revisions passed at all five servers for candidate to candidate, candidate to beta and beta to candidate.

Upgrade clients and servers one at a time with these tested contract revisions. Keep the frozen beta packages and a consistent backup until the candidate smoke workflow passes. Preserve scoped evidence when rolling a server back. The Blackbox grant and Entropy scenario map are explicit candidate inputs, so staged beta callers can continue using the shared tools during the upgrade.

`make m4-evidence` binds `dist/m4-acceptance.json`, `dist/m4-compatibility.json` and `dist/m4-regression.json` to the same five builds and tested contract files. GitHub Actions archives the results and attests `m4-manifest.json` from a successful run on `main`. Verify the attestation and report hashes for the integration owner's review. [Integration runbook](../operations/integration.md)

## Acceptance

The maintainer accepted M4 against source revision `ed3ce44836d730d070a09df0e4434d10166306cd88b36cc4db8cfd4c9c6e4807`. The attested manifest has SHA-256 `961b3198bf8dd6a4ec7d6fff6392c502d9c4a6a318a561661186340a0dfc7b50`. Verification outside CI checked the signer workflow, `main` ref, exact source revision and all three archived report digests. The verifier rejected an edited manifest and an incorrect source revision. [Attested GitHub Actions run](https://github.com/n0um3n4/alchemy/actions/runs/49050249963)
