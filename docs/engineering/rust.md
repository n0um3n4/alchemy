# Rust engineering guide

**Applies to** · ACKcident, Paradox, Entropy and shared Rust crates.  
**Review goal** · Separate correctness decisions from scheduling and transport. A result should be reproducible from a fixture and a documented budget.

## Crate and API boundaries

Use the root Cargo workspace. Keep algorithms in libraries that accept typed values and injected clocks or deterministic limits. Let thin executable crates own stdio, the MCP SDK, tracing setup, storage and shutdown. CLI and MCP adapters invoke the same use cases. Share wire types where multiple products consume them, while keeping solver states and worker models private.

- Make `RunId`, `ArtifactId` and `RequestKey` separate newtypes with checked constructors. Keep fields private. Distinguish an untrusted wire reference from a scoped, authorized handle.
- Use enums for finite outcomes, including exhausted budgets and unknown facts. Keep transport errors, invalid evidence and domain verdicts distinguishable. Add contextual detail at subsystem boundaries without exposing internal paths or payloads.
- Take `&[T]`, `&str` and borrowed views for read-only algorithms. Move owned values into long-lived tasks. Limit shared mutable state, and document allocation hot spots before introducing shared ownership or zero-copy parsing.
- Prefer explicit operations with a single responsibility. Keep scenario selection, variant, checkpoint and seed independent. Validate incompatible combinations once at admission. Avoid a separate tool for each combination.
- Apply typestate when the compiler can prevent a real error. Use ordinary data plus validated transitions for persisted, dynamically restored states.

### Example of a local transition

This small example illustrates input validation. The production constructor must also validate scope, lease state and the scenario registry.

```rust
struct Request {
    max_steps: u32,
}

struct Validated(Request);

impl TryFrom<Request> for Validated {
    type Error = &'static str;

    fn try_from(request: Request) -> Result<Self, Self::Error> {
        match request.max_steps {
            1..=10_000 => Ok(Self(request)),
            _ => Err("step budget out of range"),
        }
    }
}

fn step_budget(request: &Validated) -> u32 {
    request.0.max_steps
}
```

Keep the constructor inside the owning module. Test zero, one, the maximum and maximum plus one. After a restart, revalidate persisted records using their schema version and a fresh authorization decision.

## Execution and failure semantics

1. Acquire a bounded admission permit before spawning work. Bound the request, queue, fan-out, output and total retained bytes independently. Put a deadline on acquisition and propagate the remaining budget through child calls. Avoid holding a lock across `.await`.
2. Use monotonic time for local deadlines and logical event order for the checker. A stable seed controls only the randomness it supplies. Record externally observed decisions when replay depends on them.
3. Keep CPU-heavy parsing and search off async I/O threads. Use a capped compute pool or a semaphore before `spawn_blocking`. Once a blocking closure has started, aborting its task cannot reliably stop it. Poll cancellation and a step limit inside long loops. Use a supervised subprocess if work needs a hard memory or time boundary.
4. On shutdown stop admission, cancel children, reconcile external effects and await task termination within a deadline. Join failures must become observable. A dropped future cannot undo a committed write. Use explicit cleanup and a crash-recovery sweep for external resources.
5. Check integer conversions, elapsed-limit arithmetic and allocation sizes before doing work. Avoid panics on external input. Inherit the workspace lints in every member by setting `workspace = true` under `[lints]`. Clippy rejects `unwrap`, `expect`, `dbg!` and `todo!`. First-party crates forbid unsafe code. A necessary exception requires a separate decision, an isolated crate, a safety argument and review of each unsafe operation.

## Test the product claim

| Target | Regression worth keeping |
|---|---|
| ACKcident | Stop a worker after commit and before acknowledgement. Reconcile the observed effects from a separate connection and test cancellation during cleanup. |
| Paradox | Compare a bounded search against exhaustive enumeration on tiny histories. Shrink mismatches. A budget cutoff must never yield a successful proof. |
| Entropy | Shuffle file enumeration and compare canonical graph output. A deleted module should still lead to affected consumers through the old graph. |
| MCP adapter | Run a subprocess over stdio, test malformed frames, unsupported versions and cancellations. Assert that stdout contains only protocol traffic and stderr never contains source data. |

Use sorted output at the serialization boundary, regardless of hash iteration order. Record a failing seed plus the smallest complete input. Review golden updates as API changes. Track wall time, peak memory and work units separately in release builds. Include adversarial workloads that force early termination.

## Local and CI practice

Run `make fmt` after editing. From a clean checkout run `make fmt-check`, `make lint` and `make test`, or the suite's `make check`. Useful direct checks from the workspace root include the following.

```sh
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
cargo test --workspace --locked --release
```

Commit the workspace lockfile. Pin the release compiler and formatter, declare a tested minimum supported compiler and exercise both in CI. Test every supported feature profile, including an all-feature build only when features coexist. Review dependency origins, licenses, compiler support and advisories on lockfile changes. Treat new build scripts, procedural macros and native dependencies as executable code in the build trust boundary.

As implementations land, add property tests, fuzz targets for each external parser, dependency review, license policy and benchmark gates to the release workflow. Passing the starter checks alone cannot establish these properties.

[Cargo workspaces](https://doc.rust-lang.org/cargo/reference/workspaces.html) · [Clippy CI guidance](https://doc.rust-lang.org/clippy/continuous_integration/index.html) · [Tokio blocking work](https://docs.rs/tokio/latest/tokio/task/fn.spawn_blocking.html)
