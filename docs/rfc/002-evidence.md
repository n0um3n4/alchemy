# RFC ALC-002 • Versioned evidence across Rust and Elixir

**Status** Accepted at M1 with the embedded profile for the M2 prototypes. [Qualification record](../engineering/m1-evidence.md)

## Motivation and first profile

Link outputs through immutable artifact references. Avoid repeatedly sending source files, prompt contents or traces to a model. Preserve the distinction between durable effects, log observations and an agent's decision.

The [duplication schema](../../contracts/v1/duplication.schema.json) uses JSON Schema 2020-12 to specify a strict, executable **subset** of v1. [Twelve examples](../../examples/duplication/README.md) cover a source diff plus naive and fixed workers. The M1 contract work must add full tool requests, result payloads, alternative result states, register histories and other rules. The reference CLIs consume the documented fixture subset only.

| Field | Requirement |
|---|---|
| `schema_version` | Integer 1 for the current envelope. Reject unknown versions. |
| `kind` | Registered discriminator, validated against the producing service |
| `artifact_id` | Opaque unique reference, never a location or credential |
| `run_id` | Owning run, shared by the history and trace of one experiment |
| `producer` | Lowercase registered principal, bound by the store on write |
| `input_ids` | Parent IDs when consuming evidence. Absent on original observations. |
| `payload` | Closed, kind-specific JSON object validated before use |

IDs use 1–64 ASCII letters, digits, underscores or hyphens. Fixture IDs are memorable. Production IDs carry at least 128 random bits. Only exact integers within ±(2^53−1) are portable as JSON numbers in this profile. Use decimal strings for nanosecond timestamps in future profiles. Preserve event order. Validate uniqueness, chronology, operation coverage and provenance in code as well as schema. Store the SHA-256 of the exact immutable bytes in a sidecar manifest, validated before decoding. Compare parsed semantics across languages. An equivalent reserialization has its own byte digest.

## Rights and handoffs

| Kind | Writer | Expected consumer | Required lineage |
|---|---|---|---|
| `git_diff` | Trusted importer | Entropy | Registered immutable snapshot pair |
| `impact_report` | Entropy | Host | Diff ID, reviewed scenario map revision in manifest |
| `history` | ACKcident | Paradox | Recorder and scenario in manifest |
| `failure_trace` | ACKcident | Blackbox or scoped Synapse workflow | Same experiment as history |
| `verdict` | Paradox | Host | History ID |
| `incident_report` | Blackbox | Host or Synapse | Evidence IDs and exact event references |
| `agent_run` | Synapse | Host | Input and output references, adapter revision in manifest |

An operator or a reviewed CI policy approves a scenario. An impact report can suggest a test but cannot create permission to execute it. Delegate Blackbox read rights to one input and only the response it produces. Synapse can pass a handle without exposing the raw source to an inference model.

## Storage protocol

For the single-host profile use a private, per-workspace artifact directory and a metadata service accessible on a local socket. Standalone installations can instead use the same interface embedded in the process with a private store. A trusted launcher supplies an identity through an isolated descriptor. A reference has no inherent authority. Authenticate callers and apply stored permissions, expiry and digest checks on every access. Use separate OS accounts or an equivalent isolation boundary if different roles could read each other's directories.

1. Validate kind, producer, schema, owner, approved parent relationships, and a 1 MiB artifact limit. Allocate a new ID. Cap parent count at 16 and lineage depth at 32. Reject self-links, missing parents and cross-workspace edges.
2. Stage under exclusive ownership on the same filesystem, calculate digest and length, flush bytes, publish without overwriting, sync the containing directory and commit visibility in a transaction. Readers see only committed records. Sweep abandoned staging and unreferenced bytes after reconciling writer leases.
3. Hold a bounded read lease while consuming an object. Recheck access before publication. Revocation blocks new access including cached results. Keep local data encrypted at rest using the operator's storage policy. Return a uniform unavailable result for inaccessible IDs.
4. Begin with 24 hours of retention for raw synthetic evidence and seven days for derived summaries, subject to a configurable workspace quota of 1 GiB. Keep idempotency tombstones separate. Never retain raw inputs implicitly to keep a derived report explainable. Report expired evidence and disable unverifiable explanations. Explicitly export an approved, redacted release bundle before expiry.

Large Blackbox indexes and Entropy source trees remain behind their own import registries. For distributed Synapse, the local coordinator owns the store and publishes results. Persist task ownership in PostgreSQL. Remote workers get only authorized task descriptors and submit bounded results. A remote database connection does not grant filesystem access.

### Embedded prototype profile

The [synthetic probe](../../probes/artifact-store/README.md) implements the embedded profile with SQLite. One transaction commits the validated bytes, digest and lineage. The store retains reserved IDs and grant generations and checks both row limits and payload quota during admission. Every connection applies the persisted main database page limit. A volume quota can cover the database, journals and temporary files together. Review the embedded profile against the same scope, recovery and evidence criteria as the file and catalog profile.

## Evolution and tests

Version payload changes explicitly when adding fields to a closed schema. Ship dual readers before new writers and retain the prior supported reader through the compatibility window. Run round trips, wrong-producer tests, double publication races, corruption, filesystem exhaustion, reader expiry and writer crashes. Exercise recovery after every publication step. Compare cross-language accept/reject sets and verify all referenced evidence belongs to the declared run.

A single shared mutable SQL schema would let services couple to one another's storage migrations. Keeping the artifact boundary small costs serialization and additional cleanup work but allows independent release and replay.
