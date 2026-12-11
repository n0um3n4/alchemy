# RFC PAR-001 · Bounded, independently checkable verdicts

**Status** · Proposed for M1. [Plan](ROADMAP.md) · [Decision](ADR.md)

## MCP surface

Expose two stdio tools. The host resolves opaque IDs in the caller's scope. Calls cannot submit code, file paths or remote URLs. Recheck access to every input before reading or explaining it. These examples show tool parameters.

```json
{"name":"paradox_check","arguments":{"history_id":"art_history"}}
```

```json
{"name":"paradox_explain","arguments":{"verdict_id":"art_verdict"}}
```

The first returns a structured summary and verdict ID. The second returns the model rule, reason, witness IDs, charged budget and verification procedure. Resolve the original history for explanations. If it has expired, report unavailable evidence. Publish the analysis record and verdict atomically. A well-formed violation is a successful tool call. Malformed, inaccessible or oversized artifacts produce errors without a verdict. Cancellation releases the permit and discards unpublished work.

## Reservation history

The minimal failing example from [ACKcident](../ackcident/RFC.md) is

```json
{
  "schema_version": 1,
  "kind": "history",
  "artifact_id": "art_history",
  "run_id": "run_1",
  "producer": "ackcident",
  "payload": {
    "model": "reservation_once_v1",
    "complete": true,
    "operations": [
      {"op_id":"op_1","client_id":"worker_1","key":"order_1","action":"reserve","start_tick":1,"end_tick":2,"outcome":"committed","result":1},
      {"op_id":"op_2","client_id":"worker_2","key":"order_1","action":"reserve","start_tick":3,"end_tick":4,"outcome":"committed","result":1}
    ]
  }
}
```

The checker writes a new `verdict` artifact with producer `paradox`, a fresh artifact ID and `input_ids` containing exactly the history ID. Its payload is

```json
{
  "model": "reservation_once_v1",
  "verdict": "violated",
  "reason": "duplicate_effect",
  "witness_op_ids": ["op_1", "op_2"]
}
```

Validate the full input before making any decision. Require unique attempt IDs and globally distinct nonnegative integer ticks within the JSON safe integer range. One recorder orders invocations and responses with start strictly before end. Allow gaps. Reject overlapping attempts by a single client. Use a fresh identifier for each concurrently executing client. Require at least one recorded operation and bound identifier lengths to 64 ASCII letters, digits, underscores or hyphens. Reject unknown fields in versioned payloads.

For `reserve`, a committed result of one means one new durable effect. Zero means a committed no-op. An aborted attempt requires confirmed rollback and zero. An unknown outcome requires null. Missing observations set `complete` false. A recorder may end an unresolved attempt at an observed timeout with unknown outcome.

Sort by start tick. Remember the first committed effect per logical key. Two distinct committed effects on a key prove a violation even with other unknowns or gaps. Otherwise apply the following order.

| Condition | Verdict | Reason | Witness |
| --- | --- | --- | --- |
| Missing coverage | `inconclusive` | `incomplete_history` | Empty |
| Remaining ambiguity | `inconclusive` | `unknown_outcome` | Empty |
| Complete scan with no duplicate | `satisfied` | `no_duplicate` | Empty |

This checks at most one effect per key. A worker that never completes can satisfy the rule. The runner checks completion and expected effect count separately.

## Single-register extension

Model `register_v1` accepts one key initially holding signed integer zero. Use the same interval and ID fields. Each operation adds `value`. A write supplies a signed 32-bit integer and returns null. A read supplies null and returns the observed signed 32-bit integer. Only committed operations alter or observe state. Confirmed aborts and unknown outcomes require null results. Treat incomplete or unknown register histories conservatively using the first two rows above before search.

For example, this complete payload has no legal order. Moving the read start to tick 2 and the write end to tick 3 allows the read to occur first.

```json
{
  "model":"register_v1",
  "complete":true,
  "operations":[
    {"op_id":"w","client_id":"a","key":"x","action":"write","value":5,"result":null,"start_tick":1,"end_tick":2,"outcome":"committed"},
    {"op_id":"r","client_id":"b","key":"x","action":"read","value":null,"result":0,"start_tick":3,"end_tick":4,"outcome":"committed"}
  ]
}
```

1. Remove confirmed no-effect aborts. For every remaining operation, mark predecessors whose end tick is strictly less than its start tick.
2. Explore all enabled next operations in stable ID order. A read must match the current value. A write replaces it. Memoize fully disproved states by the exact pair of remaining-operation bitset and register value. Never mark an interrupted branch disproved.
3. A full path yields `satisfied / legal_order` with ordered committed IDs. Exhaustive failure yields `violated / no_legal_order` with all committed IDs in invocation order for independent rechecking. This set is a reproducer. It carries no minimality claim.

## Qualification workloads

Limit each input to 1 MiB and either 2,048 reservations or 24 register operations. Run at most four analyses concurrently. Enforce 100,000 expanded states, 64 MiB scratch memory per analysis and two seconds of elapsed analysis time. On any exhausted analysis budget return `inconclusive / budget_exhausted` and an empty witness. Check cancellation at least every 256 steps and before publishing.

On a 4 vCPU, 8 GiB Linux runner with local SSD, warm up for one minute. Measure from request receipt through durable verdict publication at concurrency four.

| Synthetic workload | Target per trial |
| --- | --- |
| 2,000 histories of 2,048 reservations, half with a final duplicate | p95 under 150 ms, zero wrong or inconclusive results |
| 2,000 ten-operation register histories, overlap at most three, balanced labels | p95 under 250 ms, zero wrong or inconclusive results |
| 200 highly overlapping 24-operation cases, including deliberately restricted searches | p99 under 2.5 s, all interrupted searches inconclusive |
| 100 cancellations during expansion | p99 permit release under 100 ms, server peak RSS under 512 MiB throughout |

References include [Herlihy and Wing on linearizability](https://www.cs.columbia.edu/~wing/publications/HerlihyWing90.pdf) and [MCP tool contracts](https://modelcontextprotocol.io/specification/latest/server/tools).
