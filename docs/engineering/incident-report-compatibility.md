# M1.3 incident report compatibility

Run `make test-report-compat` to check 30 valid and 49 invalid synthetic `incident_report` envelopes in Rust and Elixir. The shared corpus runs during `make check` and `make ci`.

The duplication profile requires one source trace ID. An observed duplicate cites two distinct sequence numbers in increasing order from that source. Reported gaps are inclusive, ordered and disjoint. Evidence cannot cite a sequence within a reported gap. The corpus covers both shipped reports, empty findings, valid gaps, wrong source IDs, malformed evidence, and the sequence, count and byte limits. [Blackbox RFC](../servers/blackbox/RFC.md) · [Duplication schema](../../contracts/v1/duplication.schema.json)

`make schema` also checks each report against its source fixture. Both evidence references must resolve to commits for the same logical operation on distinct attempts. The reported gaps must match the missing sequence ranges. The regression covers reversed and repeated references, a missing gap, and a gap that extends over an observed event. [Synthetic example](../../examples/duplication/README.md)
