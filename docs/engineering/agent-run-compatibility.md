# M1.3 Synapse agent run compatibility

Run `make test-agent-run-compat` to compare Rust and Elixir against 30 valid and 39 invalid synthetic `agent_run` envelopes. `make test-artifact-compat` reproduces the acceptance matrix for all seven artifact kinds in the duplication profile during `make check` and `make ci`.

The profile represents a successful run with two ordered references, the input trace followed by the output report. The references are distinct from each other and from the run artifact ID, and `output_id` matches the second reference. The corpus includes both shipped runs, self-links, swapped or missing references, wrong output IDs, other states, and the ID length and byte limits. [Synapse RFC](../servers/synapse/RFC.md) · [Duplication schema](../../contracts/v1/duplication.schema.json)

`make schema` resolves the two fixture references and verifies that the Blackbox report cites the declared trace. Its regression adds a synthetic run and checks rejection of an unrelated report, the wrong artifact kind, self-links, and a mismatched output ID. [Synthetic example](../../examples/duplication/README.md)
