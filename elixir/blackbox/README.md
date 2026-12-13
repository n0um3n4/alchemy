# Blackbox prototype

Build the escript with the repository's Elixir and OTP pins. Install the SQLite command-line program and create a private state directory for each operator. Launch the prototype over stdio after importing a synthetic trace.

```sh
(cd elixir/blackbox && MIX_ENV=test mix do deps.get --check-locked + escript.build)
mkdir -m 700 /private/blackbox-state
elixir/blackbox/blackbox import-trace /private/blackbox-state lab examples/duplication/art_source.json
elixir/blackbox/blackbox stdio /private/blackbox-state lab
```

Use `blackbox_investigate` with the imported source ID. The reply provides an incident report handle, finding count and gap count. `blackbox_timeline` returns ordered pages of up to 40 events. `blackbox_evidence` resolves one event against an owned report. The CLI command `blackbox report STATE WORKSPACE ID` prints the sealed report with its exact evidence references. Reports expire with their source and the index admits up to 64 records per workspace.

`blackbox import-otlp STATE WORKSPACE ID FILE` validates bounded OTLP JSON log and span records. The manifest reports counts and the source digest. The normalized index keeps approved IDs and timestamps, with decimal nanoseconds and separate event and observation fields. It deduplicates on those normalized values. `blackbox order STATE WORKSPACE ID LEFT RIGHT CLOCK_ERROR_NS` compares two retained ordinals using their clock bounds and span relationship. Add `left-first` or `right-first` when a trusted sequence also applies. [OTLP JSON](https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding) · [Observed timestamps](https://opentelemetry.io/docs/specs/otel/logs/data-model/#field-observedtimestamp)

Run `make test-blackbox` to reproduce golden trace findings, an OTLP manifest of four accepted records, two rejections and one deduplicated row, and the reversed-clock and inconsistent-sequence cases. The test scans the temporary index, stderr and tool replies for four dummy markers. Its network namespace contains only the synthetic offline workload. [Verification](../../scripts/test_blackbox.py)

## Deployment comparisons

Import a local synthetic snapshot with `blackbox import-deployment STATE WORKSPACE SOURCE FILE`. Use `blackbox deployment STATE WORKSPACE SOURCE DEPLOYMENT_ID OPERATION` to compare an operation around the named rollout. Resolve report ordinals with `blackbox deployment-evidence STATE WORKSPACE SOURCE SEQ`.

The input is a version 1 JSON object with `deployments` and `cohorts` arrays. Each deployment carries `id`, `service`, `minute` and `seq`. Each cohort carries `service`, `operation`, `from_minute`, `to_minute`, `requests`, `errors`, `sampling_ppm`, `covered` and `seq`. Use a shared minute origin, half-open ten-minute windows and unique sequence numbers across both arrays. Include all operations for the selected service in both windows. Blackbox stores the sanitized rows and SHA-256 of the source bytes in the private workspace. It rejects snapshots that exceed the prototype's 32 KiB stored record cap.

The rule reports the two cohort sizes and error counts when the windows resolve. It reports an increase of at least five percentage points as a correlation. It abstains when traffic proportions change, either window has fewer than 100 requests, sampling differs, coverage is missing or another rollout overlaps the window. `make test-blackbox-deployment` runs eight labeled cases offline and writes `dist/bbx-2-deployment.json`. Restore the earlier executable to roll back the rule and keep the original snapshot for audit.

## Queue observations

Use `blackbox import-queue STATE WORKSPACE SOURCE FILE` with a version 1 JSON object containing `samples`. Each sample has `queue`, `minute`, `seq`, `depth`, `attempts` and `retries`. Use cumulative attempt and retry counters, unique sequence numbers and at most one sample per queue and minute.

Run `blackbox queue STATE WORKSPACE SOURCE QUEUE LAST_MINUTE` for six consecutive samples ending at the supplied minute. It reports backlog growth and retry bursts separately. Five positive depth changes totaling at least 50 jobs qualify as rising backlog. Retries must exceed 20% of at least 100 attempts to qualify as a burst. Gaps identify missing samples, counter resets or inconsistent totals. Resolve cited ordinals with `blackbox queue-evidence STATE WORKSPACE SOURCE SEQ`.

`make test-blackbox-queue` verifies the boundaries and records the sanitized results in `dist/bbx-2-queue.json`. The queue snapshots use the existing private store and require no database migration.

## Replaying sealed trace rules

`blackbox import-trace STATE WORKSPACE FILE RULE WORKERS CHUNK_BYTES` pins the investigation revision. The default `duplicate_commit_v1` cites the first two distinct attempts. `duplicate_commit_latest_v2` cites the latest two distinct attempts. The importer bounds its parallel evaluation at four workers and reads input chunks of 64 to 16,384 bytes. `trace-manifest STATE WORKSPACE SOURCE` reports the source digest, record count, normalizer, rule revision and sequence coverage. `trace-findings STATE WORKSPACE SOURCE` reproduces the sealed findings.

Call `blackbox_compare` with two owned report IDs to compare findings, rule revisions and coverage. Reports and their manifests remain bound to the retained source. The comparison returns up to 20 added and 20 removed findings with a truncation indicator. Reimport the same immutable trace into a separate workspace to reproduce an earlier rule. Older trace records retain the original default rule revision.

The bounded trace importer stages the parsed records and computed findings in memory and publishes the complete snapshot with one SQLite insert. Retry a stopped import using the same file and rule. The same sealed snapshot reuses its ID, and changed content under that ID returns a conflict. `make test-blackbox-recovery` verifies visibility at four interruption boundaries and records the outcomes in `dist/bbx-2-recovery.json`.

## Rule canary and rollback

Run a candidate against a separate copy of the sealed sources while its prior binary and index remain available. Compare the findings and cited events before switching the active stdio command. If an unexplained finding appears, stop the canary and restart the pinned binary against its prior private state. Use the saved report IDs to verify their digests and read the original events. The beta assigns a new ID on each investigation, so reading the saved report is part of the recovery check.

`make test-blackbox-rollback M4_BETA_ROOT=/path/to/built-beta` builds a deliberately faulty rule in a disposable checkout and catches its added finding by resolving both cited events. The events belong to different orders. The drill on `cabd9ed` restored both original report digests on both MCP revisions in 8,939 ms. It verified the four records in the prior index and removed the staged build and store. The SHA-256 of `dist/bbx-3-rollback.json` for this run was `c134cb4b6c782c8de3059142efb08323f0ab03871a6a347896da076ad9f33c0f`. CI archives its own report with the integration evidence.

## Held-out accuracy

The frozen synthetic corpus uses seed `42980351` and SHA-256 `ad5bc17a47e57ae0864a759272f5cd4239dc39cbe6c5f7f201eff24ac6f75b7a`. Each rule has 100 positive, 100 negative and 50 ambiguous cases. The hosted build at `1d56f2f` scored all 1,000 cases with 100% precision and recall per rule. All 200 ambiguous cases yielded abstentions. The four rules resolved 200, 1,220, 1,475 and 1,475 references respectively, with zero contradictions.

`make test-blackbox-accuracy` produces `dist/bbx-3-held-out.json` and `dist/bbx-3-accuracy.json`. The hosted report's SHA-256 is `04e1c2112374cc2e21e48f939418f15400c094f3b57a19081f83ad27dbfac87e`. It includes the frozen labels, candidate executable digest, confusion matrices and actual observations for these synthetic cases. [Hosted evidence](https://github.com/n0um3n4/alchemy/actions/runs/49057091550)

## Large offline OTLP cases

For an operator-owned case, call `blackbox import-otlp-index STATE WORKSPACE ID FILE SERVICE...`. Each line contains a JSON object with `service_alias` and `otlp`. The `otlp` field carries a single-record OTLP log or span export envelope. Register every permitted service alias on import. Blackbox preserves the line ordinal, whitelisted structured fields and SHA-256 of the entire source. It keeps a single immutable indexed case per workspace with up to 250,000 observations. Input is bounded to 512 MiB, each line to 64 KiB and nesting to 32 levels.

The importer stages a local SQLite database and publishes it after committing the normalized records and verifying its manifest and count. Keep the private state on one filesystem. An interrupted process can leave a staged file without a published case. After stopping importers, clear abandoned staging files for that scope. Retain earlier sealed stores with their compatible executable when rolling back.

Use `blackbox otlp-index-summary STATE WORKSPACE ID` for registered service counts. `blackbox otlp-index-page STATE WORKSPACE ID [CURSOR]` reads up to 40 checked records. The `otlp-index-reader` command accepts one cursor per line for the same owned case, with an empty line requesting the first page. Each returned cursor binds that position to the sealed source digest. An expired source or mismatched cursor returns `unavailable_reference`.

`make bench-blackbox-capacity` builds a 256 MiB synthetic export with 200,000 records across ten service aliases. It records three cold imports, serves 12,000 pages across eight readers and rejects an oversized source, an unregistered alias and excessive nesting. The raw timings, resource peaks and source SHA-256 are recorded in `dist/bbx-3-capacity.json`.

The hosted reference at `f714fe8` used four vCPUs, local storage and an 8 GiB cgroup. All three cold imports finished within 6.18 seconds. The five-minute read workload measured 6.72 ms p95 with matching results on all 12,000 pages. The source SHA-256 was `57a4a92aa43ceef9d7d5a088ae62ea7a194c1c762f71b6456fe38d7fa6de98fe`, and the report SHA-256 was `5647bd2146dc03088ad22005f6095a03749e6ae71054613b3bf50ae63ccb0275`. [Hosted measurements](https://github.com/n0um3n4/alchemy/actions/runs/49068889849)
