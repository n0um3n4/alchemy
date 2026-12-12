# M1.3 Entropy artifact compatibility

Run `make test-entropy-compat` to compare both runtimes on the synthetic Entropy corpora. The shared artifact check runs these cases during `make check` and `make ci`.

| Artifact | Accepted by both | Rejected by both |
|---|---:|---:|
| `git_diff` | 29 | 38 |
| `impact_report` | 31 | 41 |

The duplication profile uses normalized relative ASCII file paths. Diff entries are unique and exclude empty components, `.` and `..`. The cases cover multiple changed files, invalid separators and characters, duplicate paths, and the path length, file count and byte limits. The validators inspect path strings as metadata. The Entropy workflow checks the declared delta against registered trees. [Entropy RFC](../servers/entropy/RFC.md)

Impact reports cite one diff. Changed and affected module lists are unique and disjoint, and scenario IDs are unique. Complete coverage requires zero unresolved edges. Partial coverage can have zero when another limitation applies. `make schema` checks the shipped report's diff reference, expected suggestion, and module lists. [Duplication schema](../../contracts/v1/duplication.schema.json) · [Synthetic example](../../examples/duplication/README.md)
