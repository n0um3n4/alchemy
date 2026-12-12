# RFC SYN-001 • A supervised distributed agent runtime

**Status** Proposed. The release tests specify intended behavior. No benchmark results are claimed.

## Contract and boundary

Run a local stdio MCP server in front of a durable scheduler. Worker nodes may run on separate hosts inside an operator-controlled network. Each connects to the same PostgreSQL database with authenticated, encrypted connections. No public listener, remote model service or arbitrary command tool is required. Use synthetic inputs and approved models throughout validation.

A versioned profile fixes the task graph, allowed agent roles, model capabilities, artifact kinds, deadline, token limit and tool allowlist. Resolve and persist its exact version at submission. Only an administrator can install profiles or change the registry. Agents may request a child from a permitted role. The scheduler validates the entire delegation and charges it to the parent's remaining budget.

| MCP tool | Arguments | Result |
| --- | --- | --- |
| `synapse_submit` | `profile`, `input_id`, `request_key` | Durable run ID and state |
| `synapse_status` | `run_id`, optional `cursor` | State, attempt counts, paged step summaries and final artifact ID when available |
| `synapse_cancel` | `run_id` | Current state and whether cancellation was accepted |

Use M1 input and output schemas. Validate caller access to each referenced object on every operation. An M4 client submits this tool call.

```json
{
  "name": "synapse_submit",
  "arguments": {
    "profile": "investigate_failure",
    "input_id": "art_source",
    "request_key": "req_demo_1"
  }
}
```

Within the caller's scope, the same key and canonical input return the original run. Reject changed input under that key. A successful run publishes this v1 artifact, retrieved by its opaque ID.

```json
{
  "schema_version": 1,
  "kind": "agent_run",
  "artifact_id": "art_agent",
  "run_id": "run_syn_1",
  "producer": "synapse",
  "input_ids": ["art_source", "art_report"],
  "payload": {
    "state": "succeeded",
    "output_id": "art_report"
  }
}
```

## Scheduling and recovery

1. Persist the request, profile version, immutable input reference, root task and initial event before acknowledging acceptance. Start with a maximum of 16 tasks, delegation depth 3, four concurrent children and a 120-second workflow deadline. Reject expansion beyond any limit.
2. Claim ready rows in short transactions using `FOR UPDATE SKIP LOCKED`, oldest eligible first. Maintain a queue-age alarm to detect starvation. Increment the generation, grant a 15-second lease and renew every five seconds using database time. Restrict each host to one budget owner. Start attempts as temporary children under a bounded `DynamicSupervisor`.
3. Record intent before dispatch. Apply a stable key derived from run, step and logical call index across retries. Retry transient, safe failures up to three total attempts with exponential backoff and jitter bounded by the deadline. Quarantine an ambiguous non-idempotent result as `needs_review`. Reject stale commits and audit the rejection.
4. Commit output references and dependency transitions atomically. Publish a join only after all required children succeed, in graph order. Terminal outcomes are `succeeded`, `failed` and `cancelled`. Serialize cancellation against completion. Stop dispatch, request cooperative shutdown and terminate stragglers after five seconds. Preserve any unresolved effects for reconciliation before closing the run.

## Local model selection

Filter installed models by capability, context window, approved digest and license policy. Reserve weights, runtime overhead, estimated key/value cache and a safety margin before launch. Calculate available capacity as the smaller of current OS headroom and remaining configured host budget after pending reservations. Keep 20% of host RAM outside the configured budget. Prefer the lowest measured latency among eligible models with a digest tie-breaker. Wait with a reason when nothing fits. Never silently switch to a cloud model.

Enforce the budget at the process boundary with OS limits on supported hosts. Terminate oversized inference processes, record the measured peak and release reservations only after confirming exit. On startup, reconcile surviving processes against reservations before accepting work.

## M4 adapter

Enable `investigate_failure` explicitly. A local model can select the approved investigator role. Only the adapter resolves `art_source` and calls `blackbox_investigate` with `{"source_id":"art_source"}`. Validate `incident_report` and its evidence references before attaching `art_report`. Give the model only categorical finding codes and counts. Refuse unregistered tools, recursive delegation to Synapse, cross-scope references and unapproved schema versions. Recheck the grant at dispatch. Exercise the same policy with a second synthetic registered tool.

## Capacity and release rehearsal

Use three isolated Linux workers with 2 vCPUs, 4 GiB RAM and eight execution slots each, plus a separate 4 vCPU, 8 GiB PostgreSQL host with SSD storage on a network below 2 ms round trip. Warm up for two minutes. Submit 20 runs per second for 30 minutes per trial, each with four 100 ms deterministic model calls and 2 KiB synthetic inputs. Stop one worker at minute ten and restart it after one minute.

Require p95 submission under 150 ms, p99 ready-to-dispatch under one second outside the outage, and recovery of every eligible lost claim within 30 seconds of node loss. Require zero lost accepted runs, stale commits or duplicate committed results. Publish the complete outage histogram separately. Benchmark real inference independently. These timings describe scheduling with fixed doubles.

Canary one worker on an additive migration. Pause promotion if queue age exceeds five seconds for two minutes or any stale write succeeds. During a database outage stop new calls, let leases lapse and reconcile dispatch records before resuming. In a separate 60-second outage drill, restore the link and drain eligible backlog within five minutes. For rollback, stop admission, drain workers, restore the previous compatible image and verify the ledger within ten minutes. Defer schema removal until the rollback window closes.

## Implementation references

- [Elixir DynamicSupervisor](https://hexdocs.pm/elixir/DynamicSupervisor.html)
- [PostgreSQL row locking and queue consumers](https://www.postgresql.org/docs/current/sql-select.html)
- [MCP tools](https://modelcontextprotocol.io/specification/latest/server/tools) and [Anubis MCP for Elixir](https://hexdocs.pm/anubis_mcp/readme.html)
