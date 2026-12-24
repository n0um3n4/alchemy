# ACKcident

Install the Rust CLI with `cargo install --locked --path servers/ackcident`. Discover the tools over stdio or list the five registered schedules from the CLI. The schedules cover the no-fault control, three individual crash points and a composite pre- and post-commit crash. Runs require an explicitly enabled [local lab](../../elixir/ackcident/README.md).

```sh
ackcident stdio /private/ackcident-state lab --lab /path/to/ackcident_lab /private/postgres-socket
```

The state directory belongs to the operator and uses mode 0700. The host supplies the registered worker escript, disposable socket and workspace at launch. Client calls carry a named scenario, variant, seed and scoped request key. The OTP schedule revision fixes the ordering of barriers. The seed participates in request identity. Repeat a key for the same run or submit a new key for a new experiment.

For a disposable loopback RabbitMQ broker, append `--rabbitmq PORT` after the
PostgreSQL socket and send `"backend": "rabbitmq"` in the run request. The
backend uses the `alchemy_ack_lab` vhost. The host owns the port and broker.

Replay takes the source run ID, worker variant and a new request key. The
journal pins the backend, schedule revision, fixture digest, worker digest and
seed. A replay creates a fresh run ID. The same replay submission returns
that ID again. Changed fixtures and worker builds return
`unsupported_schema` before admission. The additive `run_recipes` table
preserves older status records. Replay requires a run created with a saved
recipe.

Use `ackcident list STATE WORKSPACE`, `ackcident run STATE WORKSPACE --lab WORKER SOCKET 'ARGUMENTS'` and `ackcident status STATE WORKSPACE '{"run_id":"ID"}'` for the same operations from the CLI. The status uses an opaque run ID and returns history and trace handles as they become available. The SQLite journal holds up to 1,024 runs and admits four active runs per controller. Retry keys are retained for seven days after termination and then reserved.

Each run has one worker process and a 30-second worker deadline. The controller bounds BEAM schedulers, worker image size to 32 MiB and the private recorder stream to 8 KiB. It reaps the worker when the recorder surpasses its limit or the deadline expires. Full admission returns `busy`. A duplicate key returns the existing run and uses its lease. `make test-ack-limits` records the 100-request burst, the four-slot saturation test and worker termination in `dist/ack-2-limits.json`.

One controller owns each state directory. `ackcident_cancel` records a
durable cancellation request for an owned run. Status polling reports when
its worker exits and the terminal decision lands. An operator can also use
`ackcident cancel STATE WORKSPACE '{"run_id":"ID"}'`. The worker's private
pipe ties its lifetime to the controller. On restart, the successor records
unfinished work as failed or cancelled and retains its available evidence.
Use a fresh run ID and request key for another experiment.

Journal schema 3 upgrades schemas 0 through 2 and preserves run IDs,
recipes and evidence handles. Stop the controller and back up its state
directory before upgrading. Restore the backed-up directory together with
the previous controller and worker when rolling back across journal schemas.
`make test-ack-control` records recovery and cancellation in
`dist/ack-2-control.json`.

Use `ackcident metrics STATE WORKSPACE` for counts from the bounded run journal. It reports active leases and runs with a recorded reconciliation error, unexpected retry or cleanup failure. `make test-ack-diagnostics` independently removes a ledger effect after insertion, reorders or duplicates recorder frames, and checks that the affected runs stay incomplete. It writes `dist/ack-2-diagnostics.json`.

Reduce a complete duplicate with `ackcident_minimize` by source run ID and a new request key. Poll `ackcident_status` for the number of trials and best confirmed run. One parent lease owns sequential trials against fresh run IDs, and the reducer keeps a deletion only when its child independently confirms the duplicate. The beta removes the pre-commit crash from the composite schedule, then checks the no-fault control. A cancelled or incomplete trial leaves the prior evidence available for review.

Use `ackcident_export_regression` to export the pinned one-effect expectation from the original run, the reduced child or its completed reduction. Save the returned JSON and run `ackcident verify-regression STATE WORKSPACE --lab WORKER SOCKET FILE`. Append `--rabbitmq PORT` before the file argument for a RabbitMQ manifest. The verifier checks the registered fixture digest and runs the fixed variant. It requires one independently observed durable effect. Initialize a fresh disposable PostgreSQL lab with the current SQL to use the three-attempt composite scenario.

`make test-ack-reduction` verifies the export and detects a deliberately reverted fixed worker. `make test-ack-beta` exercises reduction on the isolated RabbitMQ backend alongside the original 400 matrix cases. The reports are `dist/ack-2-reduction.json` and `dist/ack-2-matrix.json`.

Run `make test-ackcident` after fetching the locked lab dependencies. It launches a separate socket-only PostgreSQL cluster for each protocol revision. The harness checks discovery, unavailable adapters, input validation before admission, retries, changed-input conflicts, actual ledger counts, scoped status and unknown outcomes. It binds the two accepted attempt records to the checked-in expected history and trace. Review the wire exchanges and counts in `dist/ack-1-wire.json`. [Expected history](../../examples/duplication/art_history.json) · [Expected trace](../../examples/duplication/art_source.json) · [Wire harness](../../scripts/test_ackcident.py)

Run `make test-ack-beta ACK_RABBITMQ_ROOT=/path/to/rabbitmq_server-4.3.6`
with the pinned OTP and Elixir toolchains. The runner creates an isolated
RabbitMQ broker and runs 25 trials of every scenario and variant against
each backend. The report at `dist/ack-2-matrix.json` also includes an MCP
RabbitMQ replay and independent before and after counts. Stop the preview
controller before restoring an earlier compatible build and retain the
run journal and artifacts. [Broker setup and cleanup](../../docs/servers/ackcident/ADR.md#disposable-broker-ownership)

## Qualification workload

`make bench-ack-qualification ACK_RABBITMQ_ROOT=/absolute/path/to/rabbitmq_server-4.3.6` uses the optimized controller, the disposable PostgreSQL lab and an isolated RabbitMQ process. The benchmark admits waves of four jobs and runs 125 cases in each of eight cells per backend. It checks independent effects and acknowledgements, retains failures and reports warm p50, p95 and p99 separately from discovery and warmup. The results go to `dist/ack-3-workload.json`.

Use `ACK_TRIALS_PER_CELL=2` for a rehearsal. The [reference workflow](../../.github/workflows/ack-qualification.yml) runs the full workload on a fresh four-vCPU Linux runner with local SSD storage. Its cgroup caps the lab at 8 GiB and disables swap. The report records the effective configuration, exact source, both executable digests and cold startup times. [Acceptance criteria](../../docs/servers/ackcident/ROADMAP.md)

## Candidate withdrawal

Use the candidate packaging workflow to obtain the two attested manifests and verify both before installing. Record the previous manifest's SHA-256 as `previous_manifest_sha256`. Dispatch the ACKcident reference workflow with the candidate packaging run ID to exercise 50 cases in the first isolated pool. Download its `ack-candidate-canary` artifact. In a second isolated pool, use the same candidate archive, the previous verified package and the first-pool report.

```sh
python3 scripts/test_ack_rollback.py rollback --pool second-pool \
  --candidate-packages candidates --previous-packages previous \
  --previous-manifest-sha256 "$previous_manifest_sha256" \
  --first-pool-report first-pool/ack-3-canary.json \
  --rabbitmq-root "$rabbitmq" \
  --namespace 'unshare --user --map-root-user --net --pid --fork --mount-proc --kill-child' \
  --output dist/ack-3-rollback.json
```

Rollback requires the verified prior manifest digest. The harness checks it before starting the disposable services and again before unpacking the prior package. The canary writes `dist/ack-3-canary.json` by default. Rollback writes `dist/ack-3-rollback.json` and rejects output or staging paths that alias the first-pool report.

The drill withdraws the controller after a committed effect and before evidence publication. It restarts with the verified prior controller and worker on the same journal, reconciles the interrupted run, checks the stored histories and traces, and reopens one slot. It then runs all eight scenario and worker combinations in a fresh journal per backend. Each matrix fits the 1,024-run retention cap while the original journal keeps its saved evidence. The final audit reconciles all three journals with the disposable database. Record the independent review against the exact candidate and report digests. [Package verification](../../docs/operations/candidate-packages.md) · [Recovery procedure](../../docs/servers/ackcident/ROADMAP.md#promotion-and-recovery)

The [offline M5 replay](../../docs/engineering/m5-evidence.md#offline-review-of-the-frozen-draft) checks the full archived drill without repeating it. A separate rehearsal of the updated harness at `65f74c4` used `--per-cell 1` in a 4 GiB disposable lab. It reconciled 68 runs with zero mismatches, active leases, open connections or remaining queues. It preserved 50 history and trace pairs and returned `needs_review` for the interruption in 50 ms. The smoke report `dist/m5-ack-review-smoke-65f74c4.json` has SHA-256 `77c2a3bad90d54f8d7a01b9c4d3bf12a0cf81f024d777968759a927a2d440d68`. Keep the full 125 cases per cell and independent review for qualification.

### Retry the four OTP keys across a package change

For candidate `b93e969`, use the verified `59e74df` package as the prior build. The older `0853f4a` controller missed a deadline in the [withdrawal drill](../../planning/evidence/ack-3-withdrawal.md#older-controller-and-retry-checks). Replay that batch in a disposable PostgreSQL lab from the repository root.

```sh
unshare --user --map-current-user --net --pid --fork --mount-proc --kill-child \
  python3 scripts/test_ack_withdrawal_keys.py --before candidates --after previous \
    --output dist/ack-keys-downgrade.json
unshare --user --map-current-user --net --pid --fork --mount-proc --kill-child \
  python3 scripts/test_ack_withdrawal_keys.py --before previous --after candidates \
    --output dist/ack-keys-upgrade.json
```

Each check waits for the four runs to complete, reopens their journal with the other package and resubmits the same keys. The run IDs, database counts, histories and traces must stay unchanged. Changing the worker variant under the first key must return `conflict`. This checks retry safety after completion. Run the full withdrawal drill above to test interruption during reconciliation. `make test-ack-control` also exercises the batch across a restart of the source build.
