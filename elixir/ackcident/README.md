# ACKcident OTP lab

The ACK-1 worker runs on Elixir/OTP with a private PostgreSQL cluster. Install the shared Elixir and OTP pins and PostgreSQL server binaries discoverable through `pg_config`. Run the test as an ordinary system user. The test creates its own data directory, listens on a private Unix socket, and stops the cluster when it finishes. [PostgreSQL cluster initialization](https://www.postgresql.org/docs/18/app-initdb.html) · [Socket configuration](https://www.postgresql.org/docs/18/runtime-config-connection.html)

From the repository root, fetch the locked dependencies and run the lab.

```sh
(cd elixir/ackcident && MIX_ENV=test mix deps.get --check-locked)
make test-ack-lab
```

The `otp_reservations_v1` lab journals one pending delivery before starting a temporary supervised task. Each attempt commits its audit row with its reservation. The naive task inserts one effect per attempt. The idempotent task first claims the shared order within the transaction. The controller acknowledges the delivery in a separate statement. [Task supervision](https://hexdocs.pm/elixir/1.18.4/Task.Supervisor.html#async_nolink/3) · [PostgreSQL conflict handling](https://www.postgresql.org/docs/18/sql-insert.html)

| Case | Deliveries | Attempts | Effects | Final acknowledgements |
|---|---:|---:|---:|---:|
| Naive control | 1 | 1 | 1 | 1 |
| Naive after-commit exit | 1 | 2 | 2 | 1 |
| Idempotent after-commit exit | 1 | 2 | 1 | 1 |
| Audit unavailable after commit | 1 | 1 | 1 | 0 |

The crashed worker never sends a normal completion. A separate read-only role observes the committed audit row before the controller redelivers. When the audit query fails, the recorder reports an unknown outcome and the delivery stays pending. The independent count query confirms the physical effects even in that case. The test saves the PostgreSQL version, private protocol frames and independent counts in `dist/ack-1-lab.json`. [Test workload](../../scripts/test_ack_lab.py)
