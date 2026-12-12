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
