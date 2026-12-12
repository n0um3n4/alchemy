# M1.3 cross-language artifact compatibility report

Run `make artifact-compat-report` to compile the reference implementations, run the v1 artifact vectors in Rust and Elixir, and write `dist/artifact-compatibility.json`. The per-kind Make targets and `make ci` use the same comparisons.

| Contract | Accepted | Rejected |
|---|---:|---:|
| Reservation history payload | 27 | 30 |
| Reservation history envelope | 28 | 44 |
| Single-register history envelope | 30 | 38 |
| Verdict envelope | 28 | 36 |
| Failure trace envelope | 30 | 41 |
| Incident report envelope | 30 | 49 |
| Git diff envelope | 29 | 38 |
| Impact report envelope | 31 | 41 |
| Agent run envelope | 30 | 39 |
| **Total** | **263** | **356** |

Every vector records the SHA-256 digest of the exact bytes, its expected outcome, and the observed outcome in each runtime. Match vectors by check, name and digest when comparing reports. The report includes the schema and Rust adapter digests, toolchain versions, and the checkout revision and cleanliness when run from Git. [Corpus and runner](../../scripts/check_artifact_compat.py) · [Duplication schema](../../contracts/v1/duplication.schema.json)

An unexpected outcome or a malformed response marks the comparison as failed. When the matrix completes, the runner publishes the report as a single file and returns nonzero if any vector disagrees with its expectation. The report contains outcome labels and digests derived from the synthetic corpus. [Synthetic fixture inventory](../../examples/duplication/README.md)

The register history vectors start with the Paradox RFC's stale read. Both validators accept that envelope as valid evidence. They check one key, unique IDs and ticks, nonoverlapping same-client intervals, signed 32-bit values and results, and a maximum of 24 operations. The vectors include incomplete and unknown observations. Legal-order search belongs to PAR-2. [Register schema](../../contracts/v1/register-history.schema.json) · [Vector generator](../../scripts/register_history_vectors.py) · [Paradox plan](../servers/paradox/ROADMAP.md)

The report covers the duplication profile's seven artifact envelopes and reservation payload, plus the proposed single-register history envelope. The stdio suite verifies the draft tool contracts with fixed examples. M1.3 still requires owner review. [MCP tool compatibility](tool-compatibility.md) · [Roadmap](../../ROADMAP.md)
