# Alchemy

**Five MCP servers for testing, explaining and coordinating software systems.**  
[Roadmap](ROADMAP.md) · [Design index](docs/INDEX.md) · [Story backlog](planning/backlog.csv) · [First sprint](docs/engineering/first-sprint.md) · [License](LICENSE)

**Experimental beta.** All five MCP servers run independently. ACKcident exercises retries against OTP and RabbitMQ, Paradox checks reservation and register histories, Blackbox investigates sealed evidence, Entropy compares immutable source revisions, and Synapse recovers leased work with an optional pinned CPU model. [Beta evidence and limits](docs/engineering/m3-beta.md)

## Start with one order

A worker reserves stock, commits, and dies before acknowledging the message. A delivery retry creates a second reservation. Can the team prove it, explain it and demonstrate a fix?

| Project roadmap | Role in the example | Setup |
|---|---|---|
| [<img src="docs/assets/logos/entropy.png" width="64" height="64" alt=""><br>**Entropy**](docs/servers/entropy/ROADMAP.md) | Finds which worker depends on the changed store | [Rust](servers/entropy/README.md) |
| [<img src="docs/assets/logos/ackcident.png" width="64" height="64" alt=""><br>**ACKcident**](docs/servers/ackcident/ROADMAP.md) | Stops the test worker at a controlled checkpoint | [Rust and an Elixir worker](servers/ackcident/README.md) |
| [<img src="docs/assets/logos/paradox.png" width="64" height="64" alt=""><br>**Paradox**](docs/servers/paradox/ROADMAP.md) | Checks for two durable effects on one order | [Rust](servers/paradox/README.md) |
| [<img src="docs/assets/logos/blackbox.png" width="64" height="64" alt=""><br>**Blackbox**](docs/servers/blackbox/ROADMAP.md) | Locates the two recorded commits in a trace | [Elixir/OTP](elixir/blackbox/README.md) |
| [<img src="docs/assets/logos/synapse.png" width="64" height="64" alt=""><br>**Synapse**](docs/servers/synapse/ROADMAP.md) | Runs a planner, two workers and a join under a model budget | [Elixir/OTP](elixir/synapse/README.md) |

## Read the plan without installing compilers

GNU Make and Python 3.11+ are sufficient for these targets.

```sh
make help
make plan
make status
make next
make backlog
make handbook
```

Use `make next` to see unblocked stories. The dependency graph in [the milestone manifest](planning/milestones.json) controls that list and guards against accidentally removing stories. The handbook target builds a single Markdown reading copy under `dist/`. Record story IDs in commit bodies. Edit the source Markdown checkboxes, then regenerate the CSV. The [design index](docs/INDEX.md) links eight RFCs and eight ADRs. Review proposed choices before implementing them.

## Run the offline example

Use a Linux x86-64 machine, GNU Make, Python 3.11+ with venv, Rust 1.92.0 with Clippy and rustfmt, Elixir 1.18.4 and Erlang/OTP 27.3.4.21. The pinned versions match this starter. Review and refresh them before production qualification. Dependency setup needs network access. The sample needs no API credentials, inference model, Docker daemon or client data.

```sh
python3 -m venv .venv
. .venv/bin/activate
make deps
make doctor
make demo
make check
```

The program reads [synthetic fixtures](examples/duplication/README.md). Rust evaluates each history and Elixir verifies trace references. The schema check also covers static Entropy and Synapse artifacts. Expected output includes these results.

```text
Naive        2 durable effect(s)   violated      1 duplicate finding(s)
Idempotent   1 durable effect(s)   satisfied     0 duplicate finding(s)
```

Use `make ci` for the starter workflow, including release-mode Rust tests and a backlog freshness check. The [GitHub Actions workflow](.github/workflows/ci.yml) runs on pushes to main, pull requests and manual dispatch. CI must expand as each milestone lands.

Use `make test-canary` to rehearse rollout decisions offline with a virtual clock. The [rehearsal record](docs/engineering/m6-rehearsal.md) also links the package transfer and isolated installation checks.

**Release preflight** `make release-check` intentionally returns a nonzero status while any story or required evidence is missing. Its checks are local and cannot authorize deployment. Read [the release runbook](docs/operations/production.md) for the separate signature, canary and review requirements.

## License

Alchemy's original code and documentation use [The Unlicense](LICENSE), SPDX `Unlicense`. Dependencies, build tools and externally supplied model weights retain their own terms.
