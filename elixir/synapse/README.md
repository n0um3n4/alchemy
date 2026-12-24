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
budget for deterministic models. The beta options below add lease recovery
and an isolated local model.

The schema is additive to the rest of the suite and belongs in an isolated
prototype database. To roll back, stop the escript and retain the database for
evidence.

## Separate scheduler and worker processes

Use `synapse stdio-queue SOCKET WORKSPACE ACTOR INPUT_ID...` for a frontend that submits and polls durable runs. Start one worker process per host with `synapse worker SOCKET WORKSPACE ACTOR INPUT_ID...`. The default worker owns one workflow at a time. Use `synapse worker --slots 8 SOCKET WORKSPACE ACTOR INPUT_ID...` to run up to eight supervised workflows with a shared model budget. Each child still reserves capacity before starting a model. PostgreSQL grants the workflow lease for 15 seconds and the owner renews it every five seconds. A replacement keeps completed steps and retries unfinished steps within their attempt limits. A lease generation fences late results and renewals.

The three-process beta test uses one private, socket-only PostgreSQL instance on a single host. Run `make test-synapse-leases` to stop the original worker before dispatch, during execution and after completion. The report in `dist/syn-2-leases.json` includes the durable states, lease generations and observed recovery times. `make test-synapse` also verifies stale result rejection while the replacement worker owns the lease.

The eight-slot test holds the model doubles open, verifies that a ninth workflow stays queued, and drains all eight active claims. Replacement workers finish all nine with one terminal result each. This uses the same socket-only disposable PostgreSQL setup.

Use `make test-synapse-capacity` on Linux with at least six available CPUs to rehearse the load. The harness uses three local worker processes with eight slots each and enables `--scheduler-fixture inventory_scheduler_sample` on those workers and their queue frontend. The registered fixture sends a 2 KiB synthetic input through four 100 ms model doubles per workflow. It sustains 20 submissions per second for 40 seconds and stops and restarts one worker. The report at `dist/syn-3-capacity-rehearsal.json` records every admission and dispatch, per-worker peak memory and the leases recovered after the stop. The reference qualification uses longer trials on the separate hosts specified in the [capacity plan](../../docs/servers/synapse/RFC.md#capacity-and-release-rehearsal).

For an existing lab, drain the older processes and apply `priv/leases.sql` as the database owner before starting the beta. Fresh lab installs include the columns in `priv/submissions.sql`. Preserve the database when rolling back, stop the beta workers, and drain their leases before restarting the earlier compatible executable.

## Four-guest reference workload

Use a dedicated Linux x86-64 host with 12 available logical CPUs, at least 22 GiB available for the lab, and 512 MiB free on an SSD for the temporary PostgreSQL image. It needs unprivileged namespaces, access to KVM and `/dev/net/tun`, a user systemd manager, and a matching running kernel and modules. Install QEMU, BusyBox, `cpio`, `iproute2`, `ping`, `socat`, OpenSSL, `e2fsprogs`, the pinned OTP and PostgreSQL 18 tools. Verify the candidate manifest attestation and package archives before using them. [Package verification](../../docs/operations/candidate-packages.md)

From the repository root, check a proposed runner before transferring packages or starting guests.

```sh
python3 scripts/synapse_reference/preflight.py --database-scratch /path/on/local-ssd
```

The preflight reports available resources, missing tools and failed or unconfirmed prerequisites together. It checks namespace creation with an empty command and queries the local user manager. It returns nonzero on any blocker. It reserves no resources. Confirm the host is dedicated, the storage is local SSD and the user manager can allocate the full lab before starting. Only the actual trials measure network and scheduler performance.

```sh
python3 scripts/synapse_reference/run.py /path/to/verified-candidates \
  --output dist/syn-3-reference --database-scratch /path/on/local-ssd
```

The runner starts three worker guests and a PostgreSQL guest on a private bridge, with temporary TLS identities for the worker and observer roles. It warms each fresh lab for two minutes, then sends 20 synthetic submissions per second for 30 minutes and stops one worker for one minute. Each trial directory records the executable and schema digests, submissions, recovered claims, latency histograms, queue age, retry counts, peak resident memory and round-trip samples. Use `--rehearsal` for one short trial to validate setup. The full reference requires three passing trials, including the 2 ms network limit. [Capacity criteria](../../docs/servers/synapse/RFC.md#capacity-and-release-rehearsal)

To review archived full trials against the verified packages, replay their ledger and timing checks without starting any guests.

```sh
python3 scripts/synapse_reference/review.py /path/to/verified-candidates \
  dist/syn-3-reference/trial-*/result.json
```

The reviewer checks every scheduled request key, warm-up flag, latency and outcome. Replies may arrive out of order. Each request must have either a unique run ID or a `busy` reply with backoff advice and its own correlation ID.

For each completed trial, the reviewer reconstructs the reserved client CPUs, three worker pairs and four database CPUs from the recorded affinity. It checks the guest sizes, 512 MiB disk image, 22 GiB memory cap, disabled swap and the original and final network and resident memory samples. The lab host still needs separate verification of available RAM and physical SSD storage.

The loss time excludes warm-up. The restart delay ends when the runner requests the replacement, before guest boot. The reviewer compares both offsets to the scheduled seconds, 600 and 60, and reports the measured milliseconds. Each completed trial must have fresh worker and run IDs. A changed filename or start timestamp cannot make a copy independent.

Include the reports from earlier attempts when reviewing another batch against the same candidate. The reviewer retains incomplete trials and network failures in the output. It exits nonzero for inconsistent evidence or when fewer than three trials pass.

## Synthetic destination timeouts

To enable the lab effect profiles, place `--effects` before the input IDs on the frontend and its eligible workers. `inventory_deduplicated` uses a stable key for the count step and retries ambiguous timeouts at most twice. `inventory_unprotected` records the attempt before sending it and reports `needs_review` when its outcome is ambiguous. Read-only workers claim only profiles registered in their own configuration. The lab destination records its effect in a separate PostgreSQL transaction.

Apply `priv/effects.sql` to an existing disposable beta database before starting the updated worker. Fresh installs include the tables. `make test-synapse-effects` checks the before- and after-recording timeouts and writes independent effect totals to `dist/syn-2-effects.json`. Drain the workers before rolling back and preserve the dispatch records so unresolved effects can be reconciled.

## Operator diagnostics

Read an owned run with `synapse diagnostics SOCKET WORKSPACE ACTOR RUN_ID INPUT_ID...`. The export includes at most 128 chronological events, counts by event type, and a truncation flag. Claim delay uses database timestamps. Each child can record slot or model-memory pressure before starting. Dispatch records include the durable attempt number and deadline, plus the model digest when a reservation selected a model.

Diagnostics use the same scope and input authorization as the run. Model exceptions are reduced to a bounded failure and successful child output retains only the typed role and integer value. Apply `priv/diagnostics.sql` to an existing disposable lab as the database owner. The additive fields can stay in place when draining workers and rolling back the executable. `make test-synapse` verifies memory waits and scans logs and exported values for a synthetic marker.

## Pinned CPU inference

On Linux x86-64, download the CPU archive from [llama.cpp b6795](https://github.com/ggml-org/llama.cpp/releases/tag/b6795) and extract it into an operator-owned directory. The `llama-b6795-bin-ubuntu-x64.zip` archive has SHA-256 `41596f563c342395122b3a2619a8a701ab11750a262c5ab62718cbf63b117115`. Use the [pinned SmolLM2-135M-Instruct Q4_K_M weights](https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF/tree/09816acd5d99df7be770d85ea30822623dab342c) with SHA-256 `2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d`. The upstream [model card](https://huggingface.co/HuggingFaceTB/SmolLM2-135M-Instruct) lists Apache-2.0. Keep model and engine files outside the checked-in source.

```sh
synapse stdio "$socket" demo actor --local-model "$launcher" "$llama" "$weights" inventory_baseline inventory_corrected
make test-synapse-model SYN_LLAMA="$llama" SYN_MODEL="$weights"
```

Provide absolute paths for the installed `priv/local_model.py` launcher, the archive's `build/bin/llama-cli`, and the verified model file. The launcher checks the executable, packaged libraries, and weights before use. This flag grants the `inventory_local_count` profile to that process. Its count step runs the model against one of two registered synthetic inputs. Its other step is deterministic. Worker and queue-only frontend processes require the same explicit grant.

Run one local model worker per host with Python 3.11+, at least 1 GiB available to Synapse, and a disposable network namespace with loopback down. The launcher creates a namespace with `unshare` when the enclosing process still has networking. It uses two CPU threads, a 256-token context, a four-second process deadline, and a 768 MiB address space limit. The model supervisor holds its slot until the launcher reaps the native process. Closing it on worker loss cancels the inference. The adapter reports time to first generated output, peak RSS and cancellation time in the disposable verification report at `dist/syn-2-local-model.json`. Drain and restart without the flag to revoke new local inference.

## Blackbox adapter for the suite lab

Supply `--blackbox EXECUTABLE STATE GRANT_FILE` before up to two explicit trace IDs on the operator command line. Both frontend and worker use the same workspace, actor and grant. Use absolute paths in an operator-owned directory. The grant is a version 1 JSON object with `workspace`, `actor`, `state` set to `enabled` and one or two `input_ids`. Set `state` to `revoked` by atomically replacing the file to deny admission and dispatch.

The `investigate_failure` profile launches the configured Blackbox stdio process, checks the advertised tool contract and passes only the opaque trace ID. The stored agent run names the returned report and includes its bounded counts. Repeating an investigation uses the same report for the same workspace and immutable trace. Run `make test-synapse-blackbox` for direct and delegated calls on both client revisions, revocation and schema mismatch. To roll back, stop the adapter processes and keep their named reports and run evidence.
