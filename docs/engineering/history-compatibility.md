# M1.3 reservation history compatibility

Run `make test-history-compat` to regenerate the synthetic corpus and pass the same JSON payloads to the Rust history checker and the Elixir history validator. The target also runs during `make check` and `make ci`. Each runtime must independently match the expected acceptance result. The harness reports the failing vector by name and checks that rejected Rust input produces no verdict.

| Inputs | Vectors | Result |
|---|---:|---|
| Valid reservation histories | 25 | Accepted by both runtimes |
| Invalid reservation histories | 28 | Rejected by both runtimes |

The accepted fixtures vary timing and order across committed duplicates, deduplicated retries, unknown outcomes, incomplete histories, and aborts. Rejected vectors cover closed fields, duplicate JSON keys, model and count bounds, IDs, unsafe numbers, overlapping operations on one client, and invalid outcomes. The integer cases include decimal JSON spellings such as `1.0` to catch disagreement between runtime decoders.

This matrix qualifies acceptance of the reservation payload subset. The artifact envelope, other artifact kinds, tool schemas, and the single-register model have separate acceptance work. [Paradox RFC](../servers/paradox/RFC.md) · [M1.3](../../ROADMAP.md)
