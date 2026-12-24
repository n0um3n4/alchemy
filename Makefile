SHELL := /bin/sh
.DEFAULT_GOAL := help
PYTHON ?= python3
export MIX_ENV := test
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: help next handbook doctor deps plan status backlog schema fixture-inventory test-plan fmt fmt-check lint build test test-rust test-elixir build-probe test-probe probe-transcripts test-tool-contracts build-artifact-compat test-artifact-compat artifact-compat-report test-history-compat test-verdict-compat test-trace-compat test-report-compat test-entropy-compat test-agent-run-compat demo check ci source-audit release-check clean
.PHONY: build-ack-lab test-ack-lab test-ack-beta test-ack-control test-ackcident test-paradox test-ack-par build-blackbox test-blackbox test-entropy
.PHONY: build-synapse test-synapse test-m2
.PHONY: test-paradox-beta

BBX_NETWORK_SANDBOX ?= unshare --user --map-root-user --net
ENT_NETWORK_SANDBOX ?= $(BBX_NETWORK_SANDBOX)
ENTROPY_TRACER ?= strace
M2_PROCESS_SANDBOX ?= unshare --user --map-current-user --net --pid --fork --mount-proc
ACK_BROKER_NAMESPACE ?= unshare --user --map-root-user --net --pid --fork --mount-proc --kill-child

help: ## List the available targets
	@awk 'BEGIN { FS = ":.*## " } /^[a-zA-Z0-9-]+:.*## / { printf "  %-18s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

doctor: ## Verify that all required development tools are installed
	@$(PYTHON) -c 'import sys; assert sys.version_info >= (3,11); import jsonschema; print(sys.version)'
	@cargo --version && rustc --version && cargo clippy --version && cargo fmt --version
	@elixir --version && mix --version

deps: ## Fetch locked Rust dependencies and install Python checks in your active environment
	cargo fetch --locked
	$(PYTHON) -m pip install -r requirements-dev.txt

plan: ## Check milestone IDs, acceptance criteria, Markdown links and JSON examples
	$(PYTHON) scripts/plan.py check

next: ## List open stories whose milestone prerequisites are complete
	@$(PYTHON) scripts/plan.py next

handbook: plan ## Export one self-contained Markdown roadmap to dist/
	$(PYTHON) scripts/handbook.py

status: ## Show completion per suite gate
	@$(PYTHON) scripts/plan.py status

backlog: ## Refresh planning/backlog.csv from Markdown checkboxes
	$(PYTHON) scripts/plan.py backlog

schema: ## Check the v1 fixture profile and artifact provenance
	$(PYTHON) scripts/check_fixture_data.py --scan

fixture-inventory: ## Export origins, digests and scan results for the synthetic corpus
	$(PYTHON) scripts/check_fixture_data.py --scan --report dist/synthetic-corpus.json

test-plan: ## Run release gate and fixture regression tests
	$(PYTHON) -m unittest discover -s tests -v

fmt: ## Apply rustfmt and mix format
	cargo fmt --all
	cd elixir && mix format

fmt-check: ## Check formatting without modifying source
	cargo fmt --all -- --check
	cd elixir && mix format --check-formatted

lint: ## Deny Clippy and Elixir compiler warnings
	cargo clippy --workspace --all-targets --locked -- -D warnings
	cd elixir && mix compile --warnings-as-errors --force

build: ## Compile both reference implementations
	cargo build --workspace --locked
	cd elixir && mix compile --warnings-as-errors

test-rust: ## Run Rust unit and documentation tests
	cargo test --workspace --locked

test-elixir: ## Run ExUnit with warnings as errors
	cd elixir && mix test --warnings-as-errors

build-ack-lab:
	cd elixir/ackcident && mix compile --warnings-as-errors && mix escript.build

test-ack-lab: build-ack-lab ## Run the ACKcident worker against disposable PostgreSQL
	$(PYTHON) scripts/test_ack_lab.py --output dist/ack-1-lab.json

test-ack-beta: build-ack-lab ## Run the 400-case ACKcident beta matrix with a pinned local RabbitMQ
	cargo build --locked -p ackcident
	$(PYTHON) scripts/test_ack_beta.py --rabbitmq-root "$(ACK_RABBITMQ_ROOT)" --namespace '$(ACK_BROKER_NAMESPACE)' --output dist/ack-2-matrix.json

.PHONY: bench-ack-qualification
ACK_TRIALS_PER_CELL ?= 125
bench-ack-qualification: build-ack-lab ## Measure ACKcident at four active runs on each isolated backend
	cargo build --locked --release -p ackcident
	$(PYTHON) scripts/bench_ack_qualification.py --rabbitmq-root "$(ACK_RABBITMQ_ROOT)" --namespace '$(ACK_BROKER_NAMESPACE)' --per-cell "$(ACK_TRIALS_PER_CELL)"

.PHONY: test-ack-soak
test-ack-soak: build-ack-lab ## Run the two-hour controller recovery workload
	cargo build --locked --release -p ackcident
	$(PYTHON) scripts/test_ack_soak.py --rabbitmq-root "$(ACK_RABBITMQ_ROOT)" --namespace '$(ACK_BROKER_NAMESPACE)' $(ACK_SOAK_FLAGS)

test-ack-control: build-ack-lab ## Exercise ACKcident cancellation and ownership recovery
	cargo build --locked -p ackcident
	$(PYTHON) scripts/test_ack_control.py --output dist/ack-2-control.json
	$(PYTHON) scripts/test_ack_withdrawal_keys.py

.PHONY: test-ack-limits
test-ack-limits: ## Check the ACKcident burst, worker timeout, and recorder limits
	cargo build --locked -p ackcident
	$(PYTHON) scripts/test_ack_limits.py

.PHONY: test-ack-diagnostics
test-ack-diagnostics: build-ack-lab ## Mutate disposable ledger and recorder evidence and verify run counters
	cargo build --locked -p ackcident
	$(PYTHON) scripts/test_ack_diagnostics.py

.PHONY: test-ack-reduction
test-ack-reduction: build-ack-lab ## Reduce a composite schedule and verify the exported regression
	cargo build --locked -p ackcident
	$(PYTHON) scripts/test_ack_reduction.py

test-ackcident: build-ack-lab ## Exercise the ACKcident CLI and MCP server
	cargo build --locked -p ackcident
	$(PYTHON) scripts/test_ackcident.py --output dist/ack-1-wire.json

test-paradox: ## Exercise the Paradox CLI, MCP server, and authorized evidence reads
	cargo build --locked -p paradox
	$(PYTHON) scripts/test_paradox.py --output dist

test-paradox-beta: ## Compare bounded register search with an independent oracle and verify MCP explanations
	cargo test --locked --release -p alchemy-contracts --test register_oracle
	cargo test --locked --release -p paradox
	cargo build --locked -p paradox
	$(PYTHON) scripts/test_paradox_beta.py

.PHONY: bench-paradox-qualification
bench-paradox-qualification: ## Measure the Paradox capacity, verdicts and cancellation
	cargo build --locked --release -p paradox
	cargo test --locked --release -p paradox --no-run
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/bench_paradox_qualification.py $(PARADOX_QUALIFICATION_FLAGS)

.PHONY: test-paradox-soak fuzz-paradox
test-paradox-soak: ## Exercise two hours of checking and cancellation plus an interrupted verdict commit
	cargo build --locked --release -p paradox
	cargo test --locked --release -p paradox --no-run
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/test_paradox_soak.py $(PARADOX_SOAK_FLAGS)

PARADOX_FUZZ_SECONDS ?= 3600
fuzz-paradox: ## Exercise history parsing and verdict transitions for measured CPU time
	cargo test --locked --release -p alchemy-contracts --test register_oracle --no-run
	mkdir -p dist
	@for phase in history_parsers verdict_transitions; do \
		ALCHEMY_PARADOX_FUZZ_SECONDS=$(PARADOX_FUZZ_SECONDS) \
		ALCHEMY_PARADOX_FUZZ_OUTPUT="$(CURDIR)/dist/par-3-$$phase.json" \
		cargo test --locked --offline --release -p alchemy-contracts --test register_oracle \
			"qualification::fuzz_$$phase" -- --ignored --exact --nocapture || exit $$?; \
	done

.PHONY: test-paradox-shadow
test-paradox-shadow: ## Shadow the optimized checker and rehearse rollback against the built beta
	cargo build --locked --release -p paradox
	$(PYTHON) scripts/test_paradox_shadow.py --beta-root "$(M4_BETA_ROOT)"

test-ack-par: build-ack-lab ## Verify the live ACKcident and Paradox handoff
	cargo build --locked -p ackcident -p paradox
	$(PYTHON) scripts/test_paradox.py --live --output dist

build-blackbox:
	cd elixir/blackbox && mix compile --warnings-as-errors && mix escript.build

test-blackbox: build-blackbox ## Verify Blackbox with networking isolated
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/test_blackbox.py --output dist/bbx-1-wire.json

.PHONY: test-blackbox-accuracy
test-blackbox-accuracy: build-blackbox ## Score all four Blackbox rules against held-out synthetic cases
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/test_blackbox_accuracy.py $(BBX_ACCURACY_FLAGS)

.PHONY: test-blackbox-deployment
test-blackbox-deployment: build-blackbox ## Compare sealed deployment cohorts with networking isolated
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/test_blackbox_deployment.py

.PHONY: test-blackbox-queue
test-blackbox-queue: build-blackbox ## Separate backlog trends from retry bursts in sealed samples
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/test_blackbox_queue.py

.PHONY: bench-entropy-qualification
bench-entropy-qualification: ## Measure cold indexing and warm MCP queries on the full Entropy fixture
	cargo build --locked --release -p entropy
	$(ENT_NETWORK_SANDBOX) $(PYTHON) scripts/bench_entropy_qualification.py $(ENTROPY_QUALIFICATION_FLAGS)

.PHONY: test-blackbox-replay
test-blackbox-replay: build-blackbox ## Replay sealed traces with different workers, chunks, and rule revisions
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/test_blackbox_replay.py

.PHONY: bench-blackbox-capacity
bench-blackbox-capacity: build-blackbox ## Measure large offline index ingestion and concurrent pagination
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/bench_blackbox_capacity.py $(BBX_CAPACITY_FLAGS)

.PHONY: test-blackbox-rollback
test-blackbox-rollback: build-blackbox ## Detect a false finding and restore the prior sealed Blackbox case
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/test_blackbox_rollback.py --beta-root "$(M4_BETA_ROOT)"

.PHONY: test-blackbox-recovery
test-blackbox-recovery: build-blackbox ## Verify interrupted trace imports and immutable retry behavior
	$(BBX_NETWORK_SANDBOX) $(PYTHON) scripts/test_blackbox_recovery.py

.PHONY: test-entropy-soak fuzz-entropy
test-entropy-soak: ## Exercise four Entropy requests and one large traversal cancellation
	cargo build --locked --release -p entropy
	cargo test --locked --release -p entropy --no-run
	$(ENT_NETWORK_SANDBOX) $(PYTHON) scripts/test_entropy_soak.py $(ENTROPY_SOAK_FLAGS)

ENTROPY_FUZZ_SECONDS ?= 3600
fuzz-entropy: ## Exercise both Entropy input boundaries for measured process CPU time
	cargo test --locked --release -p entropy --no-run
	mkdir -p dist
	@for phase in source_parsers registered_diffs; do \
		ALCHEMY_ENTROPY_FUZZ_SECONDS=$(ENTROPY_FUZZ_SECONDS) \
		ALCHEMY_ENTROPY_FUZZ_OUTPUT="$(CURDIR)/dist/ent-3-$$phase.json" \
		cargo test --locked --offline --release -p entropy "fuzz_workload::$$phase" -- --ignored --exact --nocapture || exit $$?; \
	done

.PHONY: test-entropy-rollback
test-entropy-rollback: ## Rebuild and verify a sealed Entropy report after withdrawing a parser canary
	cargo build --locked --release -p entropy
	$(ENT_NETWORK_SANDBOX) $(PYTHON) scripts/test_entropy_rollback.py --baseline-root "$(ENTROPY_BASELINE_ROOT)"

test-entropy: ## Verify source extraction, graph witnesses and the Entropy stdio server
	cargo test --locked --release -p entropy
	cargo build --locked --release -p entropy
	$(ENT_NETWORK_SANDBOX) $(PYTHON) scripts/test_entropy.py --strace "$(ENTROPY_TRACER)" --output dist/ent-1-wire.json
	$(ENT_NETWORK_SANDBOX) $(PYTHON) scripts/test_entropy_drift.py
	$(ENT_NETWORK_SANDBOX) $(PYTHON) scripts/test_entropy_coupling.py
	$(ENT_NETWORK_SANDBOX) $(PYTHON) scripts/test_entropy_branching.py
	$(ENT_NETWORK_SANDBOX) $(PYTHON) scripts/test_entropy_incremental.py

build-synapse:
	cd elixir/synapse && mix format --check-formatted && mix compile --warnings-as-errors && mix escript.build

test-synapse: build-synapse ## Exercise Synapse admission, workflow scheduling and cancellation
	$(PYTHON) scripts/test_synapse.py --output dist/syn-1-wire.json

.PHONY: test-synapse-leases
test-synapse-leases: build-synapse ## Recover workers killed around durable scheduling boundaries
	$(PYTHON) scripts/test_synapse_leases.py

.PHONY: test-synapse-outage
test-synapse-outage: build-synapse ## Recover a minute-long database outage and restore the frozen beta
	$(M2_PROCESS_SANDBOX) $(PYTHON) scripts/test_synapse_outage.py --beta-root "$(M4_BETA_ROOT)"

.PHONY: test-synapse-effects
test-synapse-effects: build-synapse ## Probe before- and after-effect timeouts in the isolated destination
	$(PYTHON) scripts/test_synapse_effects.py

.PHONY: test-synapse-model
test-synapse-model: build-synapse ## Verify the pinned model, cancellation, and native-process reclamation
	$(PYTHON) scripts/test_synapse_model.py "$(SYN_LLAMA)" "$(SYN_MODEL)"

.PHONY: test-synapse-blackbox
test-synapse-blackbox: build-synapse build-blackbox ## Exercise the scoped Blackbox MCP adapter and its denial cases
	$(PYTHON) scripts/test_synapse_blackbox.py

.PHONY: test-synapse-capacity
test-synapse-capacity: build-synapse ## Rehearse the scheduler load with three disposable local workers
	$(M2_PROCESS_SANDBOX) $(PYTHON) scripts/test_synapse_capacity.py

.PHONY: test-m3-upgrade
test-m3-upgrade: build-ack-lab build-blackbox build-synapse ## Restore disposable M2 stores and verify beta readers
	cargo build --locked -p ackcident -p paradox
	cargo build --locked --release -p entropy
	$(PYTHON) scripts/test_m3_upgrade.py

.PHONY: test-m3-pressure
test-m3-pressure: test-ack-limits build-blackbox build-synapse ## Exercise bounded pressure and recovery on all five betas
	cargo build --locked -p paradox
	cargo build --locked --release -p entropy
	$(PYTHON) scripts/test_m3_pressure.py --strace "$(ENTROPY_TRACER)"

.PHONY: test-m4
M4_TRIALS ?= 30
test-m4: build-ack-lab build-blackbox build-synapse ## Follow a source change through all five live servers
	cargo build --locked --release -p ackcident -p paradox -p entropy
	$(PYTHON) scripts/test_m4_suite.py --rabbitmq-root "$(ACK_RABBITMQ_ROOT)" --namespace '$(ACK_BROKER_NAMESPACE)' --trials "$(M4_TRIALS)" --approved-scenario worker_crash_after_commit

.PHONY: test-m4-compat
test-m4-compat: ## Check both MCP versions with a built candidate and frozen beta checkout
	$(PYTHON) scripts/test_m4_compat.py --beta-root "$(M4_BETA_ROOT)" --namespace '$(M2_PROCESS_SANDBOX)'

.PHONY: m4-evidence
m4-evidence: ## Bind the full M4 trials and compatibility matrix to the same build
	$(PYTHON) scripts/bind_m4_evidence.py

.PHONY: test-m5-delegation
M4_EVIDENCE_DIR ?= dist
test-m5-delegation: ## Replay recorded M4 traces through Blackbox and Synapse
	$(M2_PROCESS_SANDBOX) $(PYTHON) scripts/test_m5_delegation.py "$(M4_EVIDENCE_DIR)"

.PHONY: test-m5-storage-recovery
M5_STORAGE_NAMESPACE ?= unshare --user --map-current-user --keep-caps --mount --net --pid --fork --mount-proc --kill-child --propagation private
test-m5-storage-recovery: build-ack-lab build-blackbox build-synapse ## Exercise full disposable volumes across the five servers
	cargo build --locked --release -p ackcident -p paradox -p entropy
	$(PYTHON) scripts/test_m5_storage_recovery.py --namespace '$(M5_STORAGE_NAMESPACE)'

test-m2: build-ack-lab build-blackbox build-synapse ## Verify five independent prototype installations
	cargo build --locked --release -p ackcident -p paradox -p entropy
	@for product in ackcident paradox blackbox entropy synapse; do \
		$(M2_PROCESS_SANDBOX) $(PYTHON) scripts/test_m2_install.py "$$product" --output "dist/m2-installs/$$product.json" || exit $$?; \
	done

.PHONY: package-candidates test-candidate-packages
CANDIDATE_PACKAGE_DIR ?= dist/candidates
package-candidates: build-ack-lab build-blackbox build-synapse ## Assemble five versioned candidate archives and dependency notices
	cargo build --locked --release -p ackcident -p paradox -p entropy
	$(PYTHON) scripts/package_candidates.py build "$(CANDIDATE_PACKAGE_DIR)"

test-candidate-packages: ## Verify, install, exercise and remove the candidate archives in separate sandboxes
	$(PYTHON) scripts/package_candidates.py verify "$(CANDIDATE_PACKAGE_DIR)"
	@for product in ackcident paradox blackbox entropy synapse; do \
		$(M2_PROCESS_SANDBOX) $(PYTHON) scripts/test_m2_install.py "$$product" \
			--packages "$(CANDIDATE_PACKAGE_DIR)" --output "dist/candidate-installs/$$product.json" || exit $$?; \
	done

build-probe:
	cargo build --locked -p alchemy-stdio-probe
	cd probes/elixir && mix compile --warnings-as-errors

test-probe: build-probe ## Exercise the test-only MCP probes after fetching probes/elixir dependencies
	cd probes/elixir && mix run --no-compile stdio_lifetime.exs
	$(PYTHON) probes/check_stdio.py
	cargo test --locked -p alchemy-stdio-probe --test sdk_client -- --include-ignored

probe-transcripts: build-probe ## Save verified synthetic stdio exchanges to dist/
	$(PYTHON) probes/check_stdio.py --transcript dist/probe-transcripts.json

test-tool-contracts: ## Validate the proposed MCP tool schemas and synthetic examples
	$(PYTHON) scripts/check_tool_contracts.py

build-artifact-compat: build
	cargo build --locked -p alchemy-contracts --example artifact_compat

test-artifact-compat: build-artifact-compat ## Compare Rust and Elixir acceptance for the artifact corpus
	$(PYTHON) scripts/check_artifact_compat.py

artifact-compat-report: build-artifact-compat ## Write observed artifact compatibility results to dist/
	$(PYTHON) scripts/check_artifact_compat.py --report dist/artifact-compatibility.json

test-history-compat: build-artifact-compat ## Compare Rust and Elixir history payload and envelope acceptance
	$(PYTHON) scripts/check_artifact_compat.py history

test-verdict-compat: build-artifact-compat ## Compare Rust and Elixir reservation verdict acceptance
	$(PYTHON) scripts/check_artifact_compat.py verdict

test-trace-compat: build-artifact-compat ## Compare Rust and Elixir failure trace acceptance
	$(PYTHON) scripts/check_artifact_compat.py failure_trace

test-report-compat: build-artifact-compat ## Compare Rust and Elixir incident report acceptance
	$(PYTHON) scripts/check_artifact_compat.py incident_report

test-entropy-compat: build-artifact-compat ## Compare Rust and Elixir Entropy artifact acceptance
	$(PYTHON) scripts/check_artifact_compat.py entropy

test-agent-run-compat: build-artifact-compat ## Compare Rust and Elixir Synapse agent run acceptance
	$(PYTHON) scripts/check_artifact_compat.py agent_run

test: test-plan test-rust test-elixir ## Run all starter tests

demo: build ## Compare Rust and Elixir outputs with the synthetic before and after cases
	$(PYTHON) scripts/demo.py
	$(PYTHON) scripts/check_fixture_data.py --redaction

check: ## Run all starter checks in a stable order
	$(MAKE) plan schema test-tool-contracts
	$(MAKE) fmt-check
	$(MAKE) lint
	$(MAKE) test
	$(MAKE) demo test-artifact-compat

ci: check ## Add optimized Rust tests and verify the CSV is current
	cargo test --workspace --locked --release
	$(PYTHON) scripts/plan.py fresh

source-audit: ## Inspect the starter source archive and list Rust dependency licenses
	$(PYTHON) scripts/check_source_archive.py

.PHONY: test-canary
test-canary: ## Replay the two-pool canary and escalation policy on a virtual clock
	$(PYTHON) -m scripts.drill_canary

release-check: ## Block on unfinished stories or missing reviewed evidence, never publish
	$(PYTHON) scripts/plan.py release

clean: ## Remove local build products only
	cargo clean
	cd elixir && mix clean
