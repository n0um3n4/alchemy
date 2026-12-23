# M5 candidate security assessment

**Review status** Pending independent review. This assessment covers the five Linux x86-64 archives from source `b93e969c95e491d7f59434afb0ef2c1a8a77bdbcd690c57f5c98affc010a310e`. Their manifest SHA-256 is `394c96595f22ac9ce0d9e33dab1a78dd965d21b5a644e437939b72bc6bca0933`. [Attested archives](https://github.com/n0um3n4/alchemy/actions/runs/49084435071) · [M5 evidence](m5-evidence.md#dependency-isolation-and-packaging-checks)

## Dependency finding for review

The 2026-12-23 UTC scan matched [CVE-2026-139965](https://cna.erlef.org/cves/CVE-2026-139965.html) to Postgrex 0.22.4 in the ACKcident worker and Synapse archives. Both SBOMs also list Decimal 3.2.1. The publisher rates the issue Low (2.1). It requires an application to bind a Decimal with an untrusted exponent to a numeric query parameter. [Hex lists 0.23.1 as the first fixed release](https://hex.pm/packages/postgrex/advisories).

The frozen applications expose no such parameter in the reviewed paths.

- [ACKcident's ledger](../../elixir/ackcident/lib/alchemy/ackcident/ledger.ex) binds run identifiers, integer attempts and integer reservation deltas. The [lab schema](../../elixir/ackcident/priv/lab.sql) has no numeric or decimal column.
- [Synapse admission](../../elixir/lib/alchemy/synapse/admission.ex) accepts bounded identifiers and resolves a registered profile revision. The [submission path](../../elixir/synapse/lib/alchemy/synapse/submissions.ex), [scheduler ledger](../../elixir/synapse/lib/alchemy/synapse/ledger.ex) and [synthetic destination](../../elixir/synapse/lib/alchemy/synapse/effects.ex) bind no client-supplied Decimal. The [schema](../../elixir/synapse/priv/submissions.sql) has no numeric or decimal column.

Independent review must confirm applicability and record the disposition. Revisit this assessment if a caller can supply numeric values or a new decoder constructs Decimal structs. A driver upgrade changes both packages and requires a new candidate. The [scan record](m5-evidence.md#dependency-isolation-and-packaging-checks) keeps the match visible alongside the earlier results.

## Operator authority

The v1 deployment uses local stdio clients in one organization and an operator-controlled private network for Synapse workers. The launcher configures workspace, process identity, state directories and dependency access. Tool inputs carry scoped references and typed arguments. Stdio frames carry protocol replies on stdout, with diagnostics on stderr. [MCP stdio transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#stdio) · [Alchemy authority decision](../adr/002-authority.md) · [Implementation threat review](../../SECURITY.md#threat-review-for-implementation)

## Product controls

The package checks exercised the evidence or run reference shown below on both MCP revisions. Each used a registered reference under its owner first, then compared the reply and diagnostic for that reference in a different workspace with those for an absent reference. The exported synthetic cases also cover rejection of an unexpected argument. [Package isolation report index](m5-evidence.md#dependency-isolation-and-packaging-checks) · [Replay procedure](../operations/candidate-packages.md)

| Product | Boundary | Evidence to review |
|---|---|---|
| ACKcident | The operator registers the disposable lab and the controller allocates each run. | The scope check used `ackcident_status`. Database inspection verified a read-only observer and constrained worker writes. The withdrawal replay also reconciled the interrupted run and its owned resources. [Authority and rollback](../servers/ackcident/RFC.md) · [Withdrawal transcript](../../planning/evidence/ack-3-withdrawal.md) |
| Paradox | The host grants access to a scoped history. Verdict explanations resolve that history again. | The scope check used `paradox_check`. The rollback drill revoked a result and recomputed from the retained synthetic history. [History authority](../servers/paradox/RFC.md) · [Rollback results](m5-evidence.md#recovery-and-rollback) |
| Blackbox | The offline importer registers sealed cases and retains the approved telemetry fields. | The scope check used `blackbox_investigate`. Isolation and redaction controls use synthetic traces. Exact candidate replay compared direct and delegated reads and checked missing evidence and grant revocation. [Trace contract](../servers/blackbox/RFC.md) · [Delegation results](m5-evidence.md#dependency-isolation-and-packaging-checks) |
| Entropy | The registered snapshot pair governs the analysis. The extractor parses immutable source and records unresolved references. | The scope check used `entropy_impact`. The offline fixture checks cover the registered trees and the recovery drill restores a verified index after corruption. [Immutable source decision](../servers/entropy/ADR.md) · [Recovery results](m5-evidence.md#recovery-and-rollback) |
| Synapse | The operator configures workspace, actor and eligible profiles. Delegation to Blackbox needs an explicit grant that is checked at dispatch. | The scope check used `synapse_status` in a different workspace and with a different actor in the same workspace. The role audit compared fresh and upgraded Postgres grants. Delegation replay verified refusal after revocation and observed zero model dispatches. [Scheduler and adapter contract](../servers/synapse/RFC.md) · [Privilege and delegation results](m5-evidence.md#dependency-isolation-and-packaging-checks) |

## Package and host controls

Attestation verification checked the workflow identity and frozen source. Digest verification checked all five archives against the manifest. The controls rejected the other signing workflow, a mismatched source, a changed manifest and modified copies of the archives. The SBOM and scan evidence records the versions checked and the scan results. [Package verification](../operations/candidate-packages.md) · [Dependency and provenance evidence](m5-evidence.md#dependency-isolation-and-packaging-checks)

Deployment review covers the service accounts and filesystem isolation that protect the stores and the network policy for Synapse workers. The recorded storage and database drills preserve the recovery measurements for that review. [Storage and recovery evidence](m5-evidence.md#recovery-and-rollback) · [Production review criteria](../operations/production.md#required-evidence-per-server)
