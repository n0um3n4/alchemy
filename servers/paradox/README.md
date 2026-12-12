# Paradox prototype

Install with `cargo install --locked --path servers/paradox`. Paradox needs a private artifact directory and a host-selected workspace. The CLI and server run the same reservation validator and checker.

```sh
paradox analyze examples/duplication/art_history.json
paradox import /private/paradox-state lab examples/duplication/art_history.json
paradox grant /private/paradox-state lab art_history
paradox stdio /private/paradox-state lab
```

The import command registers a validated history under the recorder's scope. The grant command gives Paradox a lease on that history for up to 24 hours. MCP calls use `paradox_check` with `history_id` or `paradox_explain` with `verdict_id`. Verdict publication includes the checked artifact, original lease generation and measured elapsed time in one transaction. The explanation charges zero register search states and scratch bytes for reservation checks. `paradox revoke STATE WORKSPACE HISTORY_ID` also blocks explanations that depend on the revoked grant.

The timing table is added when the store opens. Existing verdicts remain readable through the artifact library. An older investigation can be checked again to create a timed explanation.

`make test-paradox` verifies seven reservation outcomes including a confirmed duplicate with an unrelated unknown attempt and the zero-effect safety case. It rejects malformed imports before writing a verdict and compares the exact CLI and MCP results on both revisions. [Corpus](../../examples/paradox/reservation-cases.json) · [Wire tests](../../scripts/test_paradox.py)

`make test-ack-par` connects the deployed prototype processes to the same scoped evidence store with an explicit grant. The independent PostgreSQL query counts two effects and one acknowledgement for the naive retry. Paradox cites `op_1` and `op_2` from that exact history. When the audit is inaccessible the checker returns `inconclusive` for the partial history. The run exports the conversations, history, witness and counts in `dist/m2-ack-par.json`. [ACKcident setup](../ackcident/README.md)
