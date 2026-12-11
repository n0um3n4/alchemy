# M1.3 reservation verdict compatibility

Run `make test-verdict-compat` to compare Rust and Elixir against 28 valid and 36 invalid synthetic verdict envelopes. Both validators must independently match the expected result for every case. `make test-artifact-compat` runs the history and verdict corpora together during `make check` and `make ci`.

| Verdict | Reason | Witnesses |
|---|---|---|
| Violated | `duplicate_effect` | Two distinct operation IDs |
| Satisfied | `no_duplicate` | Empty |
| Inconclusive | `unknown_outcome`, `incomplete_history`, or `budget_exhausted` | Empty |

The corpus covers all three outcomes and five reasons, both checked-in verdicts, the 1 MiB boundary, and invalid versions, producers, parent IDs, payload shapes, and witnesses. The schema regression covers contradictory verdicts and missing or repeated witnesses that the original schema accepted. [Paradox RFC](../servers/paradox/RFC.md) · [Duplication schema](../../contracts/v1/duplication.schema.json)

The SQLite probe checks the verdict's artifact ID and declared history ID against the stored metadata after checking the digest and source grant. Its regression changes each field in a synthetic verdict while keeping the digest consistent. Either mismatch makes the verdict unavailable. The envelope validators check the witness IDs for shape and distinctness. Resolving witnesses against history belongs to the Paradox explanation workflow. [Probe](../../probes/artifact-store/README.md) · [Paradox plan](../servers/paradox/ROADMAP.md)
