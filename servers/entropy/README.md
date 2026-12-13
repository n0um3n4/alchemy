# Entropy prototype

Entropy indexes two immutable revisions of a synthetic tree and explains which
modules a change can affect. It runs independently on Linux x86-64 with Rust
1.92.0. Build the binary with `cargo build --locked --release -p entropy`.

```sh
entropy snapshot "$state" demo base "$base_tree"
entropy snapshot "$state" demo head "$head_tree"
entropy diff "$state" demo edit base head
entropy cycles "$state" demo base
entropy stdio "$state" demo
```

Use fresh operator-owned directories for state and each source revision. The
importer seals SHA-256 digests and parsed findings in an immutable index. Impact
queries read those indexes after the original directories have changed or been
removed. Point an MCP client at the stdio command and call `entropy_index` with
`snapshot_id: base`, or `entropy_impact` with `diff_id: edit`. Pass its report ID
and a module name to `entropy_explain` for a shortest known path. The operator
can read the full evidence with `entropy report "$state" demo "$report_id"`.

The prototype accepts one Rust `src/` tree and Elixir files with explicit
top-level modules. It resolves explicit Rust crate paths and simple imports, as
well as literal Elixir module calls and simple aliases. Macro expansion,
conditional code, custom aliases and dynamic dispatch can leave unresolved
references. Each resolved edge carries a source digest and line range.
Unresolved references and exclusions make coverage partial. A partial report
can justify a known path and leaves other paths uncertain.

Each import is bounded to 8,192 directory entries, 64 MiB of source and 64 KiB
per file. The index accepts up to 16,384 modules, 131,072 references and 65,536
function counts. Sealed snapshots are capped at 32 MiB. An impact report that
exceeds the v1 artifact limits returns `busy` without publishing a report.
Symlinks, generated dependency directories and build scripts are skipped.
MCP calls take only opaque IDs in the process's configured workspace.
The optional `inventory_scenarios_v1` argument to `entropy diff` pins the
synthetic integration mapping. When a known path reaches an affected
`Inventory.Worker`, the impact report suggests `worker_crash_after_commit`.
Unmapped diffs leave the suggestions empty. The client owns test selection
and approval.

`make test-entropy` uses a disposable network namespace and `strace` to verify
zero subprocesses and zero network calls when indexing. The [reference
oracle](tests/reference-oracle.json) covers 20 resolved and ten unresolved
references per language. The generated transcript at `dist/ent-1-wire.json`
records both MCP revisions, cross-workspace denial and cancellation.

State is separate from the other servers. Upgrading from the fixture runner
requires no database migration. To roll back, stop the process and retain its
workspace directory for reproducibility. The Tree-sitter runtime and Rust
grammar are MIT-licensed. The Elixir grammar is Apache-2.0.

## Architecture drift

Call `entropy_drift` with a registered `diff_id` and `policy_id` set to `inventory_layers_v1`. The example policy forbids references from `Inventory.Domain` and its submodules to `Inventory.Storage` and its submodules. Entropy compares observed edges by their endpoint modules and reports the supplying source digest and span. A shifted source line preserves the identity of an inherited violation.

Cycle changes track strongly connected component membership across the two snapshots. Each reported component has a closed path in its own revision. A split can report retained smaller cycles. An expansion can cite a path through a newly joined member. Results are bounded by the tool response limit.

Drift requires both snapshots to carry the same supported extractor revision. Reimport immutable inputs to enroll an older snapshot for comparison. The earlier snapshots remain readable for index and impact. Roll back by using the prior executable with its original registered snapshots.

## Historical coupling

Register a trusted, immutable first-parent manifest with `entropy history STATE WORKSPACE HISTORY_ID FILE`. Supply version 1 JSON with `shallow` and `commits`. Each commit has `revision`, `parents` with the first parent first, and `changes`. A change names a `module` with `kind` set to `touch`, or `from` and `to` module identifiers with `kind` set to `rename`. Provide commits in first-parent order from oldest to newest. The importer accepts bounded manifests with up to 512 commits and checks the chain before storing it.

Call `entropy_coupling` with the opaque history ID and a module. Entropy excludes merges and commits touching more than 50 distinct modules, counts each module once per eligible commit and includes both names on a rename. Rankings require at least three joint touches and use the exact ratio of joint to union touches. The report includes its first and last revisions, shallow flag, exclusions and denominator. `make test-entropy` records the 3/7 example and edge cases in `dist/ent-2-coupling.json`. Registered histories use a new record kind and can be retained when rolling back the executable.

## Function decision counts

The `entropy_static_v3` policy starts at one per named function. For Rust it adds one for each `if`, `while`, `for`, match arm, match guard and short-circuit operator. Nested named Rust functions have their own counts. For Elixir it adds one for each `if`, `unless`, `for`, `with`, arrow clause, guard and short-circuit operator. Anonymous closure bodies and macro expansions are outside the named-function policy. Duplicate function keys are marked with a null count in `entropy inspect`.

`entropy_drift` compares counts by the same language, qualified name and arity. It emits deltas for unambiguous matches and preserves ambiguous counts in the source snapshots. Run `make test-entropy` for the annotated Rust and Elixir cases in `dist/ent-2-branching.json`. Reimport immutable inputs to compare branch counts from an earlier extractor revision.

## Incremental snapshots

`entropy update-snapshot STATE WORKSPACE NEW SOURCE_DIR PRIOR [MAPPING_REVISION]` publishes a new generation and reports how many source files skipped parsing. `entropy snapshot STATE WORKSPACE ID SOURCE_DIR [MAPPING_REVISION]` builds a cold generation. Both commands default to mapping revision `default_v1`. Use a new mapping revision when the operator's source mapping changes. The mapping revision and the extractor revision identify which cached parses are eligible for reuse.

The importer rereads and hashes bounded files, then reuses parsed structure where the path and digest match. It resolves edges against the current module set, including when an unchanged source references a deleted module. Cache data stays in the sealed workspace record. An earlier generation or an oversized cache triggers fresh parsing within the existing record limit.

Publication takes an exclusive workspace lock. A concurrent writer receives a retryable busy code. Readers can continue to use sealed generations, and the next writer discards an interrupted staging file. Existing records remain readable without migration. Stop writers before rolling back the executable and retain the sealed generations. `make test-entropy` compares 100 synthetic commits and records the results in `dist/ent-2-incremental.json`.

## Qualification workload

`make bench-entropy-qualification` generates a 50 MiB synthetic tree with 5,000 Elixir files, 10,000 modules and 40,000 explicit edges. It creates 30 independent sealed stores and requests eviction of the source file pages before each cold index. The warm phase rotates between two registered diffs, each with two changed modules and 98 affected modules. It verifies all 100 persisted reports.

The reference runner used four vCPUs, local ext4 storage and an 8 GiB cgroup with swap disabled. At source `3e35f8a`, Entropy measured a 4.51 s cold p95, 89,848 KiB peak RSS and a 149.5 ms warm p95. The binary SHA-256 was `eae23c213791fc89011b92bb8c05be81fa3438f00841627854b257020bc171fb`. The fixture digest was `94ad1c756b371374387b0bc8fec548421651b385b014e947d45fd604ff901666`, and the raw report SHA-256 was `1f674dfab13413b31dcd36c8abb76a1ac56f5a76b36785b23a4cf00aec0c26e0`. [Reference run and archived fixture](https://github.com/n0um3n4/alchemy/actions/runs/49058443815)

## Sustained pressure

`make test-entropy-soak` exercises four concurrent stdio requests on synthetic Rust and Elixir source graphs. `make fuzz-entropy` spends one measured CPU hour on source parsing and another on registered diff handling. The hosted jobs at `e2ac3e6` completed with zero failures. They verified 16,213 sealed reports and measured cancellation inside a traversal at 4.95 ms.

The hosted soak report SHA-256 is `8569310b9ba83fe03ae96cf9202b75107145e076d5612d1788e93e2e69f57eca`. The parser and diff report digests are `cfb17f2986c4cc4c6defd3e48bee96be1bb7afeea3786a066b7151a3da34d29a` and `d8c29dea3004e3316f074846a636e572e048d525f6c7036c354587370e46207c`. The artifacts include raw wave timings, resource usage and the generator seed. [Hosted qualification](https://github.com/n0um3n4/alchemy/actions/runs/49060261050)

## Parser rollback

If the candidate changes an expected result, stop analyses and preserve the source revisions and affected reports. Quarantine the associated index generation. Restore the pinned reference binary, reimport the immutable sources into a fresh workspace, and compare the regenerated graph and impact reports with the reference before resuming.

Build the reference checkout at `3e35f8a` with `cargo build --locked --release -p entropy`, then run `make test-entropy-rollback ENTROPY_BASELINE_ROOT=/path/to/reference`. The drill compares the candidate and reference against the annotated cases and the full benchmark fixture. A separate control omits a module and reports partial coverage. The hosted drill at `c3c38fe` preserved that generation in quarantine and restored all 40,000 edges and the report affecting 98 modules in 5.14 seconds. The report SHA-256 is `4cb523254895c92f69f70ff7656566db27e40bf558c85874c640670086f6ad98`. [Hosted rollback evidence](https://github.com/n0um3n4/alchemy/actions/runs/49073418495)
