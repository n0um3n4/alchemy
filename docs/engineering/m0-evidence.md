# M0 qualification record

## M0.1 Clean builds and failure controls

Two fresh Ubuntu 24.04 x86-64 GitHub workers tested commit `3b4dd9b`. Each passed `make ci`, removed the Rust and Elixir build products with `make clean`, then passed `make check` again. Each runner injected a failing Rust test and a failing ExUnit test one at a time. In both cases the expected test assertion caused `make ci` to exit 2, and the injected file was removed. [First run, 59 seconds](https://github.com/n0um3n4/alchemy/actions/runs/48858617686) · [Second run, 63 seconds](https://github.com/n0um3n4/alchemy/actions/runs/48858622049)

The workflow used Rust and Cargo 1.92.0, Elixir and Mix 1.18.4, Erlang/OTP 27.3.4.21, Python 3.12.3 and `jsonschema` 4.26.0. Recorded SHA-256 digests follow.

| Manifest | SHA-256 |
|---|---|
| `Cargo.lock` | `53a1b73f9e9f9361e0a82086ae8dafe15a246e21b472af4f6dc411118cf15dfb` |
| `requirements-dev.txt` | `756cc9e506ae4ee1a6f6c0507088b5cfc0dc8ba350fb2d2d46f1ffa72033adb6` |

To repeat, manually dispatch `ci.yml` with `reproduce=true`. The independent runs keep their setup, regular CI, clean rebuild and negative-control observations in the job output.

## M0.2 Reviewed fixture change

`a22bdb1` fixes a fixture checker that accepted a worker-crash event as evidence of a second commit. The regression mutates the second evidence reference from sequence 4 to sequence 2. It failed before the fix and passed afterward. The reviewed local diff was fast-forwarded into `main`, and the push passed CI. In an isolated checkout, `git revert --no-commit HEAD` on `a22bdb1` restored exactly its parent's tree. The feature branch had no release workflow, and the local release preflight blocked with unfinished stories. [Commit diff](https://github.com/n0um3n4/alchemy/commit/a22bdb1cd098e4dc35267cd9b664e37bb5d0b54743bb9ced83f0df19ad6a9fe7) · [CI run](https://github.com/n0um3n4/alchemy/actions/runs/48858771324)

## M0.3 Synthetic corpus

The [fixture inventory](../../examples/duplication/README.md) describes all 12 artifacts. `make schema` rejects a marked synthetic log and checks the checked-in fixtures. `make demo` verifies both executables return only fixed diagnostics when given a synthetic free-text sentinel. The data owner still needs to approve the corpus.

## M0.4 Starter distribution

`make source-audit` inspected all 78 files in the source archive from `34e5b3d` and printed the Rust dependency license declarations. The archive check passed for build caches, model weights, environment files and fixture secret patterns. The [distribution inventory](starter-distribution.md) records the Rust and Python license metadata and the boundary for future model and package qualification.
