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
