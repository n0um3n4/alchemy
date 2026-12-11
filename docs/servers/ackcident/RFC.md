# RFC ACK-001 · Replay a crash at a queue boundary

**Status** · Proposed for M1 review. **Implementation** · Rust coordinator and MCP adapter, Elixir/OTP example application, isolated PostgreSQL. [Plan](ROADMAP.md) · [Decision](ADR.md)

## Scope and expected behavior

A lost acknowledgement can lead to repeated delivery. Launch a packaged workload, place a worker exit at an observable boundary and compare durable effects across implementations. A completed experiment can demonstrate a bug. Its run state describes evidence collection, while [Paradox](../paradox/RFC.md) judges the property.

### Scenario matrix

For one synthetic order, the expected pairs below are **attempts / new reservations**. The worker crashes once at the named boundary. Every complete case finishes with one acknowledged order.

| Scenario | Naive | Idempotent | Independent observation |
| --- | --- | --- | --- |
| `no_fault` | 1 / 1 | 1 / 1 | Baseline |
| `worker_crash_before_commit` | 2 / 1 | 2 / 1 | First transaction rolls back |
| `worker_crash_after_commit` | 2 / 2 | 2 / 1 | First effect survives the exit |
| `worker_crash_after_ack` | 1 / 1 | 1 / 1 | Delivery is already closed |

## Invocation contract

The following are proposed `tools/call` parameters on stdio. The SDK supplies the negotiated wire metadata. Use closed JSON schemas, opaque identifiers and structured results. Return only bounded summaries and handles.

```json
{
  "name": "ackcident_run",
  "arguments": {
    "scenario": "worker_crash_after_commit",
    "variant": "naive",
    "seed": 7,
    "request_key": "demo_1"
  }
}
```

| Tool | Arguments | Result and guarantees |
| --- | --- | --- |
| `ackcident_list_scenarios` | Empty object | Installed IDs, revisions, allowed variants and bounds |
| `ackcident_run` | As above, unsigned 32-bit seed, optional installed backend | New run ID and state, or current record on identical retry |
| `ackcident_status` | `run_id` | State, attempt count and published `history_id`, `trace_id` when available |
| `ackcident_replay` | `run_id`, `variant`, new `request_key` | Fresh run using the saved fixture and schedule |
| `ackcident_cancel` | `run_id` | Current state, idempotent even after completion |
| `ackcident_minimize` | `run_id`, new `request_key` | New reduction job ID in the run namespace, polled through status |
| `ackcident_export_regression` | `run_id` | Inline manifest for a pinned CLI test, up to 8 KiB |

Journal the normalized request and owner-scoped request key atomically with admission. Within the documented retention window, reject reuse with different arguments. Record `admitted → running → reconciling → completed` or a terminal `failed` or `cancelled`. Update state conditionally by revision. At most four concurrent jobs per runner, with one slot per reduction including its sequential children. Reject excess admission immediately. Each run has a 30-second deadline, one active worker, three deliveries and a 1 MiB private journal limit. Cap each log stream and keep it outside MCP stdout. An operator provisions disposable lab slots. The model cannot select a host, credential, SQL statement, executable, PID or deployment.

## Worker and recorder protocol

1. The Rust coordinator claims an expiring lease and a fresh database namespace. An OTP supervisor owns the queue manager and temporary workers. The manager monitors attempts and gates the next consumer on transaction reconciliation.
2. The coordinator allocates a stable order key and distinct attempt IDs. A private bounded channel carries a run nonce, attempt number, increasing sequence, named barrier and controller decision. Workers await release or exit at each barrier. Reject stale or repeated frames. Timeouts stop the schedule.
3. The naive worker inserts one effect per attempt. The fixed worker claims a unique logical order key using `INSERT … ON CONFLICT DO NOTHING RETURNING`. Only a successful claim produces an effect. Commit the claim, effect and per-attempt audit including delta together. Acknowledge after commit. The OTP control uses a separate queue transaction.
4. A dedicated connection reconciles committed audit records, actual effects and queue state after worker death. Require confirmed rollback before marking an attempt aborted. Ambiguous outcomes stay unknown. Publish immutable outputs before closing the lease. A stale owner cannot publish after losing its lease.

### RabbitMQ adapter

At beta, require a second backend, `rabbitmq`, alongside the `otp` control. Pin the backend in each replay. Use an isolated queue, one confirmed order publication, one consumer, manual acknowledgement on the delivery channel and prefetch one. Close the dedicated channel on worker death. Verify broker redelivery using the stable message ID and redelivery flag. Never republish the order to simulate a retry. For the after-ack barrier, publish a control message only after issuing the acknowledgement. Await delivery to the same consumer to prove credit was released. Exclude control messages from business counts. A local acknowledgement call alone is insufficient. On ambiguous broker state stop the run as incomplete. A missing acknowledgement never reverses a confirmed database commit.

## Evidence boundary

For the naive post-commit case, the v1 `failure_trace` payload is

```json
{
  "events": [
    {"seq":1,"event":"committed","operation_id":"order_1","attempt":1},
    {"seq":2,"event":"worker_crashed","operation_id":"order_1","attempt":1},
    {"seq":3,"event":"redelivered","operation_id":"order_1","attempt":2},
    {"seq":4,"event":"committed","operation_id":"order_1","attempt":2}
  ]
}
```

Change the last event to `deduplicated` for the fixed worker. Trace `operation_id` maps to the history's `key`. Each history `op_id` identifies one attempt. Use [the exact history shape](../paradox/RFC.md#reservation-history) with producer `ackcident`, distinct artifact IDs and the same run ID. One coordinator assigns logical ticks at invocation and reconciliation. Set `complete` false on gaps or premature termination. With no recorded attempt, report missing evidence and omit the history. Never infer an effect from a queue acknowledgement.

## Extensibility and regression testing

Register new scenarios through reviewed code implementing a typed fixture builder, permitted barrier sequence, bounded fault list, expected matrix and cleanup hook. Reject unknown revisions, action names or limits before launch. Include one composite fixture with a pre-commit crash followed by a post-commit crash.

For a complete duplicate, try removing each optional fault in order. Rerun each candidate in isolation and retain a deletion only on the same confirmed duplicate for the original key. Recheck the final candidate with Paradox at M4. Cap reductions at eight trials and 240 seconds. Return the best confirmed child ID and whether the search exhausted its budget. Avoid claiming global minimality. Export the scenario revision, seed, fixture digest, retained steps, fixed variant and expected count of one. The CLI revalidates this data against its local registry. Never export shell commands. Replay controls selected barriers only. General deterministic simulation is deferred.

## References

[MCP tools](https://modelcontextprotocol.io/specification/latest/server/tools) · [RabbitMQ acknowledgements](https://www.rabbitmq.com/docs/confirms) · [OTP child restart policies](https://hexdocs.pm/elixir/Supervisor.html) · [PostgreSQL transactions](https://www.postgresql.org/docs/current/tutorial-transactions.html) · [Conflict handling](https://www.postgresql.org/docs/current/sql-insert.html)
