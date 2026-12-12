# ACKcident prototype

Install the Rust CLI with `cargo install --locked --path servers/ackcident`. The stdio server exposes `ackcident_list_scenarios`, `ackcident_run` and `ackcident_status`. Runs use the two registered OTP schedules and an explicitly enabled [local lab](../../elixir/ackcident/README.md).

```sh
ackcident stdio /private/ackcident-state lab --lab /path/to/ackcident_lab /private/postgres-socket
```

The state directory belongs to the operator and uses mode 0700. The host supplies the registered worker escript, disposable socket and workspace at launch. Client calls carry a named scenario, variant, seed and scoped request key. The OTP schedule revision fixes the ordering of barriers. The seed participates in request identity. Repeat a key for the same run or submit a new key for a new experiment.

Use `ackcident list STATE WORKSPACE`, `ackcident run STATE WORKSPACE --lab WORKER SOCKET 'ARGUMENTS'` and `ackcident status STATE WORKSPACE '{"run_id":"ID"}'` for the same operations from the CLI. The status uses an opaque run ID and returns history and trace handles as they become available. The SQLite journal holds up to 1,024 runs and admits one active run. Retry keys are retained for seven days after termination and then reserved. The operator should preserve a stopped controller's journal and recreate its disposable lab when an attempt remains unresolved. Controller-loss recovery is tracked in [ACK-2](../../docs/servers/ackcident/ROADMAP.md#ack-2-beta-with-controlled-replay-and-cleanup).

Run `make test-ackcident` after fetching the locked lab dependencies. It launches a separate socket-only PostgreSQL cluster for each protocol revision. The harness checks discovery, unavailable adapters, input validation before admission, retries, changed-input conflicts, actual ledger counts, scoped status and unknown outcomes. It binds the two accepted attempt records to the checked-in expected history and trace. Review the wire exchanges and counts in `dist/ack-1-wire.json`. [Expected history](../../examples/duplication/art_history.json) · [Expected trace](../../examples/duplication/art_source.json) · [Wire harness](../../scripts/test_ackcident.py)
