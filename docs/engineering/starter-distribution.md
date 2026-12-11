# Starter distribution inventory

The starter distribution is a source snapshot from `git archive`. Alchemy's original code and documentation are declared under [The Unlicense](../../LICENSE). The [Cargo workspace](../../Cargo.toml) and [Mix project](../../elixir/mix.exs) record the same license. The source archive carries the locked Rust dependency graph and the Python development requirements. Dependencies resolve separately during setup.

## Declared dependency licenses

| Resolved Rust dependency | Version | Declared license |
|---|---|---|
| `itoa` | 1.0.19 | MIT OR Apache-2.0 |
| `memchr` | 2.8.4 | Unlicense OR MIT |
| `proc-macro2` | 1.0.107 | MIT OR Apache-2.0 |
| `quote` | 1.0.47 | MIT OR Apache-2.0 |
| `serde`, `serde_core`, `serde_derive` | 1.0.230 | MIT OR Apache-2.0 |
| `serde_json` | 1.0.157 | MIT OR Apache-2.0 |
| `syn` | 3.0.10 | MIT OR Apache-2.0 |
| `unicode-ident` | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 |
| `zmij` | 1.0.23 | MIT |

The Mix project declares no external dependencies. A fresh Linux Python 3.13 virtual environment resolved `jsonschema` 4.26.0, `attrs` 26.1.0, `jsonschema-specifications` 2025.9.1, `referencing` 0.37.0 and `rpds-py` 2026.9.1. Each distribution declared MIT in its package metadata. Python transitive versions are a snapshot of the observed resolution.

## Reproduce the inventory

Run `make source-audit` from the commit you intend to distribute. It checks the Git source archive for the license and dependency manifests, build caches, common model weight formats, environment files and the synthetic fixture scan. It lists the declared licenses from `cargo metadata --locked`. For Python, install `requirements-dev.txt` into a fresh virtual environment and inspect installed distribution metadata with `importlib.metadata`.

Model weights have their own terms. The starter archive contains code and synthetic examples. Future executable packages and model bundles require their own dependency notices, provenance and redistribution review under the [production runbook](../operations/production.md).
