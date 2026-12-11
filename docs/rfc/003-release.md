# RFC ALC-003 • A suite release made from independently qualified packages

**Status** Proposed · **Decision** M1 · **Owners** Release lead and five service maintainers

## Version model

Maintain one repository and independent semantic versions for each server. A suite version selects one tested combination. Record each server version, target, artifact digest, schema capabilities, MCP profiles, required services and permitted adapter versions. Keep the original package digests when promoting from the private canary. A changed byte requires fresh qualification of the changed candidate. Tag component releases using `component/vX.Y.Z` and suites using `alchemy/vX.Y.Z`.

Support Linux x86-64 first. Publish three Rust executables and two self-contained OTP releases, service-specific launch instructions and an optional manifest-driven installer. Qualify actual embedded ERTS and OS library dependencies. Include a separate lab bundle with the Elixir sample, PostgreSQL migrations, RabbitMQ configuration and image digests. Do not ship client data, model weights or third-party code without redistribution clearance.

## Release flow

1. Close M0–M4, freeze the reviewed schemas and identify a known recovery point. Build all packages from one immutable commit using locked dependencies and pinned builders. Generate a software bill of materials, license report and provenance per package.
2. Collect M5 product evidence independently. Rerun suite tests on the staged bytes. Preserve source revision, toolchains, workload inputs and environment. Reproduce a second build or explain any byte differences. Sign the packages and manifest using an identity reserved for protected release automation.
3. Stage in an isolated operator pool. Verify digests, signatures and authorization policy before installing. Run integration and recovery checks with canary traffic. Compare with a previous signed build or a retained qualified beta. The first release must have a usable recovery point or an explicit stop-and-isolate procedure.
4. Record signed external decisions and redacted local evidence as described in [the release runbook](../operations/production.md). A verified human decision authorizes publication. The local Makefile preflight cannot publish packages.
5. On failure freeze promotion and record affected digests. A component may be rolled back alone only when that combination has passed compatibility testing. Otherwise restore the entire prior set. Never replay mutations as part of an upgrade.

## Compatibility policy

Document the active suite and previous stable minor for at least 90 days after promotion. Keep old readers and migrate data through expand, verify, switch and retire. Test both mixed directions. A security issue may shorten compatibility only with a published risk assessment and a migration path. Treat a change to verdict semantics, an evidence rule, tool inputs, or an alias that changes effects as a versioned contract change. Record a new model or rule revision and provide an old-versus-new comparison.

## Open decisions and validation

At M1 pick a signing identity provider, registry and independent verifier. Store their trust roots outside the artifacts. Require a rejected unauthorized signer and a tampered-package exercise. Confirm published support owners have the capacity to meet the policy before M6. A monolithic binary would simplify version selection but require users to install all runtimes and grant access to every adapter.
