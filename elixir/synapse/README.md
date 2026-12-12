# Synapse prototype

Synapse runs a named workflow on one Elixir/OTP node with a private PostgreSQL
socket. The registered `inventory_summary` profile uses deterministic model
doubles. It compares the observed and expected reservation counts in an
operator-approved synthetic input.

Use the pinned Elixir and OTP releases and a fresh PostgreSQL cluster with a
private Unix socket and TCP disabled. Apply [the schema](priv/submissions.sql)
as the disposable cluster owner. It installs the `synapse_worker` role and
its table grants. Build the escript and launch it with an operator-selected
actor, workspace and input allowlist.

```sh
(cd elixir/synapse && MIX_ENV=test mix deps.get --check-locked)
make build-synapse
elixir/synapse/synapse stdio "$socket" demo actor inventory_baseline inventory_corrected
```

A client can submit `inventory_summary` with one of the registered input IDs
and a request key. Identical retries return the original run, including after
reconnect. A changed input under the same key returns a conflict.
`synapse_status` shows progress and the final artifact ID. The operator can
read the artifact and ordered typed results with the `result` command.

```sh
elixir/synapse/synapse result "$socket" demo actor "$run_id" inventory_baseline inventory_corrected
```

The worker admits one active run at a time from a queue of up to 16 active
requests per scope. The profile admits a planner, two children and one join.
Each child reserves memory and a slot before model execution. The budget tracks
the synthetic model's configured memory estimate and releases a reservation
when its owning process exits. Cancellation serializes with dispatch and
completion in PostgreSQL and stops the active tasks.

Run `make test-synapse` as an ordinary user with the PostgreSQL server tools on
`pg_config`'s path. It creates disposable databases, verifies one admitted
run under concurrent retries and captures both MCP revisions in
`dist/syn-1-wire.json`. The tests verify reverse completion and 500 generated
cancellation schedules. The prototype uses one worker and a static memory
budget for deterministic models. Lease recovery, OS memory enforcement and
real inference belong to the [later Synapse stages](../../docs/servers/synapse/ROADMAP.md).

The schema is additive to the rest of the suite and belongs in an isolated
prototype database. To roll back, stop the escript and retain the database for
evidence.
