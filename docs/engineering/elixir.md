# Elixir and OTP engineering guide

**Applies to** · Synapse, Blackbox and the ACKcident sample worker.  
**Review goal** · A reviewer can explain which process owns each resource, what survives a restart and what prevents duplicate effects.

## Design processes around failure boundaries

Begin with pure modules for parsing, ranking, scheduling decisions and state transitions. Introduce a process when a lifetime, resource or failure boundary requires one. Keep protocol decoding separate from domain functions. Version the cross-language fixture corpus with the public schemas.

| Concern | Suggested owner | Failure behavior |
|---|---|---|
| MCP transport | Supervised session process | Stop intake on EOF and reconcile work according to the tool contract |
| Synapse durable claims | PostgreSQL and a bounded claim loop | Expire leases, fence stale writers and recover pending work |
| One supervised attempt | Temporary child with a monitor | Report termination to the owner, which decides whether retry is safe |
| Blackbox evidence analysis | Bounded task supervisor | Isolate bad input, return a typed failure and release the memory reservation |
| ACKcident checkpoint | Queue manager plus a monitored worker | Observe exit, reconcile the transaction and redeliver only when authorized |

Use `:one_for_one` for independent children. Use `:rest_for_one` only when later children depend on the lifetime of an earlier child, and test the order. Set restart intensity and shutdown limits deliberately. A temporary attempt must have one retry owner. Avoid combining automatic permanent child restarts with an independent durable retry loop.

## Keep effects explicit

Use pattern matching and tagged tuples to distinguish malformed input, admission refusal, ambiguous effects and terminal outcomes. Translate untrusted strings through a fixed vocabulary. Never create atoms from input, task IDs, tool names or model responses. Use bounded binary identifiers with a registry when process lookup is needed.

This illustrative pure function separates the retry decision from the scheduler. `remaining` counts permitted retries after the current attempt. The caller also checks the deadline and lease generation.

```elixir
defmodule RetryPolicy do
  @type effect :: :absent | :committed | :unknown
  @type decision :: :retry | :complete | :needs_review | :stop

  @spec decide(effect(), non_neg_integer()) :: decision()
  def decide(:committed, _remaining), do: :complete
  def decide(:unknown, _remaining), do: :needs_review
  def decide(:absent, remaining) when remaining > 0, do: :retry
  def decide(:absent, 0), do: :stop
end
```

The example assumes a reconciled operation with one intended effect and an otherwise retryable failure. An irreversible external operation with an unknown outcome needs a separate reconciliation path. A timed-out call alone cannot establish absence. Persist stable request keys, attempt identities and effect records transactionally where possible. Reject stale lease generations on every final write.

## Concurrency and resource limits

- Never run a slow model call, scan or database wait inside the central scheduling callback. Delegate to bounded workers and monitor completion. For `Task.Supervisor.async_nolink`, handle the result and `:DOWN` paths, remove the monitor with `Process.demonitor(ref, [:flush])` on success and ignore late replies from retired attempts.
- Bound admission before sending more messages. A supervisor's child limit alone cannot bound the caller's mailbox. Track queue age, active tasks, memory, reductions and dropped work. Reconcile multiple independent host budgets before scheduling a model.
- Use `System.monotonic_time/1` for elapsed time on one node. Use a durable shared authority for cross-node lease expiry. A GenServer call timeout does not cancel the work. Propagate cancellation explicitly and observe worker exit before freeing reservations.
- Stream large inputs with byte and record limits. Avoid retaining a multi-megabyte binary via a small sub-binary in long-lived state. Measure before copying or moving data into ETS. Decide who owns each table and what happens on owner exit.
- Confine environment reads to runtime configuration and validated startup paths. Keep logs off stdout for stdio servers. Log run references, reason codes and aggregate counts. Scrub telemetry metadata, crash reports and exception inspection paths as well as application logs.

## Testing and release discipline

Use `start_supervised!` for per-test owners, unique process names and explicit handshakes at failure checkpoints. Test with monitors and `assert_receive` under bounded deadlines. Avoid sleeps to manufacture ordering. Use `async: true` only for isolated tests. Shared application configuration, global process names or a shared database fixture require isolation or serialization.

1. Verify pure transitions with table-driven and generated inputs. Include duplicate delivery, unknown effect and exhausted retry budgets.
2. Crash an attempt before commit, after commit and after acknowledgement. Verify persisted state from another connection. A transaction isolated inside a single test process can hide real commit behavior.
3. Stop a node during active work, delay renewal, replay a stale result and race cancellation against completion. Assert one durable outcome and bounded recovery. Capture the random seed, fixture and transition trace.
4. Stream bad records beside valid ones. Assert bounded memory, policy-compliant diagnostics and zero fixture secrets in stdout, stderr, crash output or telemetry.
5. Exercise the actual release artifact with runtime configuration. Rehearse a graceful drain and restart, a compatible database migration and a rollback with pending tasks.

Use the root `make check` for suite checks. For focused checks from the Mix project, run the following commands.

```sh
cd elixir
mix format --check-formatted
MIX_ENV=test mix compile --warnings-as-errors
MIX_ENV=test mix test --warnings-as-errors
```

Compilation and the test suite have separate warning paths. Commit `mix.lock` when dependencies are introduced. Pin a tested Elixir/OTP pair and add a second supported pair in CI before promising compatibility. Review dependency build tasks and native extensions. Add Credo, Dialyzer and dependency audits as reproducible project tasks before release. Cache PLTs by OTP, Elixir and lockfile digest. Document any suppressed diagnostic with a reason and review trigger.

[Supervisor](https://hexdocs.pm/elixir/Supervisor.html) · [DynamicSupervisor](https://hexdocs.pm/elixir/DynamicSupervisor.html) · [Task.Supervisor](https://hexdocs.pm/elixir/Task.Supervisor.html) · [GenServer](https://hexdocs.pm/elixir/GenServer.html) · [Mix test options](https://hexdocs.pm/mix/Mix.Tasks.Test.html)
