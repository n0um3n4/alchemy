# Paradox

Install on Linux with `cargo install --locked --path servers/paradox`. Paradox needs a private artifact directory and a host-selected workspace. The CLI and server use the same reservation and single-register checkers.

```sh
paradox analyze examples/duplication/art_history.json
paradox import /private/paradox-state lab examples/duplication/art_history.json
paradox grant /private/paradox-state lab art_history
paradox stdio /private/paradox-state lab
```

The import command registers a validated history under the recorder's scope. The grant command gives Paradox a lease on that history for up to 24 hours. MCP calls use `paradox_check` with `history_id` or `paradox_explain` with `verdict_id`. Verdict publication includes the checked artifact, original lease generation and measured elapsed time in one transaction. The explanation charges zero register search states and scratch bytes for reservation checks. `paradox revoke STATE WORKSPACE HISTORY_ID` also blocks explanations that depend on the revoked grant.

For `register_v1`, a satisfied witness lists every committed operation in a legal order. A violation lists the committed operations in invocation order for independent search. Incomplete histories, unknown outcomes and exhausted search all return an inconclusive verdict with explicit reasons. The checker bounds concurrent analyses at four, scratch memory at 64 MiB per analysis, time at two seconds and search at 100,000 states. Cancellation releases its permit and discards uncommitted analysis records.

Opening the store adds `verdict_analyses` to retain the model revision, SHA-256 of the running executable and charged states and scratch bytes. Existing timed reservation verdicts can still be explained. Perform a rollback by draining the server before restarting the earlier binary against the private store. Preserve the input artifacts and the post-upgrade analysis records so the earlier and later results can be audited separately.

`make test-paradox` verifies seven reservation outcomes including a confirmed duplicate with an unrelated unknown attempt and the zero-effect safety case. It rejects malformed imports before writing a verdict and compares the exact CLI and MCP results on both revisions. [Corpus](../../examples/paradox/reservation-cases.json) · [Wire tests](../../scripts/test_paradox.py)

`make test-paradox-beta` compares the bounded search with direct enumeration on 10,000 seeded histories and exercises three search budgets and cancellation. It records CLI and MCP results on both protocol revisions, including permuted and renamed inputs, exact witness replay, stored analysis charges and a revoked grant in `dist/par-2-register.json`. [Oracle](../../crates/alchemy-contracts/tests/register_oracle.rs) · [Register wire tests](../../scripts/test_paradox_beta.py)

`make test-ack-par` connects the deployed prototype processes to the same scoped evidence store with an explicit grant. The independent PostgreSQL query counts two effects and one acknowledgement for the naive retry. Paradox cites `op_1` and `op_2` from that exact history. When the audit is inaccessible the checker returns `inconclusive` for the partial history. The run exports the conversations, history, witness and counts in `dist/m2-ack-par.json`. [ACKcident setup](../ackcident/README.md)

## Reference workload

`make bench-paradox-qualification` warms the checker for one minute per trial and measures four concurrent MCP calls through durable publication. Reservation histories run in batches across fresh scoped stores to respect the 16 MiB quota. Each trial verifies 2,000 reservation histories, 2,000 ten-operation registers and 200 overlapping registers. An optimized checker test cancels 100 searches during expansion and checks that every permit returns and no verdict or charges are published.

The four-vCPU reference run at `8a7cada` used local ext4 storage and an 8 GiB cgroup with swap disabled. The highest reservation p95 across the three trials was 28.0 ms. The corresponding register p95 was 21.8 ms, overlapping register p99 was 76.9 ms and cancellation p99 was 0.054 ms. Peak RSS across all trials was 20,148 KiB. Every observed verdict matched its expected outcome, including 100 inconclusive overlap cases per trial. The report SHA-256 was `96d7045864f05be7455eade4ca7c8e663d08c2c2372045ecde24be7a8056b8ea`. [Reference run and raw observations](https://github.com/n0um3n4/alchemy/actions/runs/49058968535)
