# M1.3 failure trace compatibility

Run `make test-trace-compat` to compare Rust and Elixir against 30 valid and 41 invalid synthetic `failure_trace` envelopes. `make test-artifact-compat` includes these cases in `make check` and `make ci` alongside the history and verdict corpora.

The v1 envelope requires the `ackcident` producer, opaque artifact and run IDs, and a closed payload of 1 to 4,096 events. Both runtimes enforce the 1 MiB limit and require strictly increasing positive sequences and positive attempts within the JSON safe integer range. The corpus covers both shipped traces, all four event types, gaps, repeated attempts, and invalid versions, event order, and duplicate fields. [Duplication schema](../../contracts/v1/duplication.schema.json) · [ACKcident RFC](../servers/ackcident/RFC.md)

The Elixir fixture reader validates the envelope before returning a report and records skipped sequences as gaps. The regressions reject oversized sequence and attempt values that the reader previously accepted, and reordered events that previously passed `make schema`. Run `make demo` to verify the original duplicate-commit and deduplicated reports. [Blackbox RFC](../servers/blackbox/RFC.md) · [Synthetic example](../../examples/duplication/README.md)
