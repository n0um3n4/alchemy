# RFC BBX-001 • Offline incident reconstruction

**Status** Proposed for M1 review. The first release investigates a bounded case on one machine. Thresholds are qualification targets.

## Interface

The Elixir/OTP server runs over stdio with outbound networking disabled. A trusted local importer registers synthetic, sanitized sources under opaque IDs. Validate ownership and retention on every read, including on cache hits. Decline arbitrary paths, URLs, live credentials, SQL and raw client data.

| MCP tool | Arguments | Result |
| --- | --- | --- |
| `blackbox_investigate` | `source_id` | An `incident_report` reference and bounded summary |
| `blackbox_timeline` | `report_id`, optional `cursor` | Up to 100 structured event summaries with ordering and uncertainty flags |
| `blackbox_evidence` | `report_id`, `source_id`, `seq` | Approved fields for one referenced record or an access-safe error |
| `blackbox_compare` | `left_report_id`, `right_report_id` | Added and removed findings, rule revisions and changes in coverage |

For the [ACKcident](../ackcident/RFC.md) M4 trace, invoke the tool with these MCP parameters.

```json
{
  "name": "blackbox_investigate",
  "arguments": {"source_id": "art_source"}
}
```

The source is a v1 `failure_trace` from `ackcident`. Its four events for `order_1` are `committed`, `worker_crashed`, `redelivered` and `committed` across attempts 1, 1, 2 and 2. Store this artifact and return its reference.

```json
{
  "schema_version": 1,
  "kind": "incident_report",
  "artifact_id": "art_report",
  "run_id": "run_bbx_1",
  "producer": "blackbox",
  "input_ids": ["art_source"],
  "payload": {
    "findings": [
      {
        "rule": "duplicate_commit",
        "confidence": "observed",
        "evidence": [
          {"source_id": "art_source", "seq": 1},
          {"source_id": "art_source", "seq": 4}
        ]
      }
    ],
    "gaps": []
  }
}
```

Require strictly increasing positive sequence numbers, a known event type, a logical operation ID and a positive attempt. Flag a gap if sequence numbers skip. The rule requires two distinct attempts with recorded commits for one logical operation. A final `deduplicated` event yields no such finding. A repeated copy of one record cannot satisfy the rule. [Paradox](../paradox/RFC.md) independently tests the business invariant against durable history. A trace alone establishes only what was recorded.

## Import and indexing

A separate local CLI stages sanitized OTLP JSON logs and spans, deployment markers and queue samples. A sealed manifest records source digests, service aliases, sampling coverage, clock bounds and normalizer revisions. Normalize records into a local store with stable source IDs and original record ordinals. Keep import metadata outside the suite artifact payload. Permit only structured timestamps, opaque trace and span IDs, relationships, service aliases, status classes, queue counts and approved deployment IDs. Drop bodies and arbitrary attributes before persistence. Reject an unsupported encoding, malformed identity or conflicting record under one ordinal.

Use bounded supervised workers and a single writer to build a temporary on-disk index. Limit uncompressed input to 512 MiB, individual records to 64 KiB, nesting to 32 levels and cases to 250,000 records. Accept no archives. On cancellation, timeout or quota breach, discard staging. Publish only after checksums and counts agree, using an atomic same-filesystem rename. Bind cursors to one snapshot. Cache by scope, manifest digest and rule revision. Retire expired material after active reads finish.

## Order and interpretation

Keep source and observation times separately. Use a known clock error bound to form a time interval. Infer temporal order from non-overlapping intervals only. Keep source sequence constraints within each ordered stream. Connect span parents to child starts without requiring parent completion first. Mark conflicts and missing parents explicitly. A deterministic topological traversal uses source ID and ordinal to break display ties. Flag incomparable records and isolate contradictory cycles.

A deployment rule compares ten-minute windows immediately before and after a rollout for the same service and operation. Require at least 100 requests per window, comparable sampling and no overlapping rollout. Report a correlation if the error fraction rises by at least five percentage points. Include both denominators and error counts. Abstain on missing coverage or a changed traffic mix across operation cohorts.

For one queue, require six consecutive one-minute samples. Flag rising backlog after five positive depth deltas and at least 50 additional jobs. Report a retry burst separately when retries exceed 20% of at least 100 attempts in that interval. Handle counter resets as gaps. Emit evidence references for every positive finding. Treat ambiguous causation as unresolved.

## Qualification and recovery

For each rule, score a disjoint synthetic corpus of 100 positives, 100 negatives and 50 deliberately ambiguous cases. Require at least 95% precision, 90% recall, abstention on all ambiguous cases and 100% resolvable evidence. Count skipped positives as misses. Publish generator versions, raw counts and denominators. These scores measure fixture behavior only.

On a 4 vCPU Linux host with 8 GiB RAM and a local SSD, use 200,000 records totaling 256 MiB across ten services. Start each trial with an empty index and cold file cache. Require import plus report within 60 seconds, peak resident memory below 1 GiB and temporary index space below 2 GiB. After indexing, run eight readers for five minutes at 40 combined page requests per second. Require p95 under 250 ms and zero inconsistent pages. Bound investigation execution at 90 seconds.

Canary the new rules against a copy of the synthetic corpus. Block promotion on any unexplained evidence difference. On failure, restore the previous pinned binary and rule set, select its last validated index and verify the previous digest within ten minutes. Rebuild missing indexes from sealed sources. When a source expired, return an explicit unavailable result. Never substitute a newer case.

## Implementation references

- [OpenTelemetry log timestamps and trace context](https://opentelemetry.io/docs/specs/otel/logs/data-model/)
- [OpenTelemetry span relationships](https://opentelemetry.io/docs/specs/otel/trace/api/)
- [OTLP JSON encoding](https://opentelemetry.io/docs/specs/otlp/)
- [MCP tool schemas](https://modelcontextprotocol.io/specification/latest/server/tools)
