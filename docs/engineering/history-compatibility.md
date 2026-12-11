# M1.3 reservation history compatibility

Run `make test-history-compat` to regenerate the synthetic corpus and pass the same JSON payloads and envelopes to Rust and Elixir. The target runs during `make check` and `make ci`. Each runtime must independently match the expected acceptance result. The harness reports the failing vector by name and checks that rejected Rust input produces no stdout.

| Inputs | Accepted by both | Rejected by both |
|---|---:|---:|
| Reservation history payloads | 27 | 30 |
| Reservation history envelopes | 28 | 44 |

The accepted fixtures vary timing and order across committed duplicates, deduplicated retries, unknown outcomes, incomplete histories, and aborts. Both validators treat the JSON integer `-0` as zero for ticks and effect counts. Decimal spellings such as `1.0` are rejected. Other rejected vectors cover closed fields, duplicate JSON keys, model and count bounds, IDs, unsafe numbers, overlapping operations on one client, and invalid outcomes.

The envelope cases check the version, artifact kind, producer, IDs, closed fields, and the 1 MiB limit. The positional array cases failed before the Rust decoder enforced JSON objects for the envelope, history, and each operation. The Rust storage probe uses the same envelope validator before publication and when deriving a verdict. Other artifact kinds, tool schemas, and the single-register model have separate acceptance work. [Paradox RFC](../servers/paradox/RFC.md) · [M1.3](../../ROADMAP.md)
