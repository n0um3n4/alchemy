# M4 • One order, two effects

**Acceptance owner** Integration lead · **Prerequisite** All five M3 betas. The examples in the repository are expected outputs for two variants. This procedure must also exercise live, isolated processes.

## Prepare the environment

1. Verify all candidate digests, SDK and schema versions. Provision one disposable PostgreSQL namespace, an isolated RabbitMQ virtual host and a lab-only Elixir application. Configure explicit barriers before commit, after commit and after acknowledgement. Use a dedicated low-privilege account per role.
2. Register synthetic source snapshots with a static call from `Inventory.Worker` to `Inventory.Store` and one unresolved dynamic edge. Register the module-to-scenario mapping. Seed one order with quantity one, sufficient stock and no previous effects. Keep control database reads independent of the worker.
3. Start each MCP server as a separate client subprocess. Record the negotiated version, capabilities and tool schemas. Load the `investigate_failure` workflow with the approved Blackbox adapter. Use a deterministic agent double for the repeatable suite and a pinned local model for a separate smoke test. Never allow source or raw log text into model inputs.
4. Record environment hashes, master seed, nonce and deadline. Set a run quota and require an explicit approval between test recommendation and execution. Each repetition starts with clean resources and unique request keys. The IDs below are fixture aliases.

## Runbook

| Step | Call | Observable expected result |
|---|---|---|
| 1 | `entropy_impact({"diff_id":"diff-1"})` | `Inventory.Worker` is reachable. Coverage is partial. The reviewed map suggests `worker_crash_after_commit`. |
| 2 | `ackcident_run({"scenario":"worker_crash_after_commit","variant":"naive","backend":"rabbitmq","seed":7,"request_key":"demo_1"})` | The approved lab admits one experiment. Poll `ackcident_status` with its ID until terminal. |
| 3 | Independent lab read | One logical order, two delivery attempts, two committed reservations, final acknowledgement. One trace and one history share a run ID. |
| 4 | `paradox_check({"history_id":"art_history"})` | `violated` with reason `duplicate_effect`. Use `paradox_explain` to resolve both witness operations. |
| 5 | `blackbox_investigate({"source_id":"art_source"})` | One observed duplicate finding cites sequences 1 and 4. No causal claim beyond available evidence. |
| 6 | `synapse_submit({"profile":"investigate_failure","input_id":"art_source","request_key":"req_demo_1"})` | Poll `synapse_status`. The successful agent run references a report with the same finding and evidence. |
| 7 | `ackcident_replay({"run_id":"run_1","variant":"idempotent","request_key":"demo_2"})` | A new experiment reaches the same barrier, redelivers the job and records effect deltas 1 and 0. |
| 8 | Repeat steps 3–6 with the new references and request key | Exactly one committed effect, eventual acknowledgement, satisfied safety verdict and zero duplicate findings. Export the regression manifest and rerun it in CI. |

Run 30 clean repetitions per variant on the real broker and compare with the OTP control. Normalize IDs and timings only for semantic comparisons. Retain the original signed reports and reconcile every created resource. Treat the duplicated reservation in the naive case as an expected positive control.

## Negative controls

| Change | Expected behavior |
|---|---|
| Remove final history observation, set `complete=false` and leave one observed commit | Inconclusive verdict. A complete trace cannot upgrade it. |
| Record an unknown outcome beside a known duplicate | Proven duplicate still fails the property. |
| Acknowledge before committing, then lose the worker | Zero durable effects can satisfy the safety property. Separate completion assertion fails. |
| Remove Entropy mapping or hide a dynamic edge | No inferred authorization. Retain the mandatory baseline tests. |
| Replay the same request key, then change its arguments | Original run is returned first, then a conflict. No extra experiment. |
| Revoke source access or disable the adapter | Reject before tool dispatch. Preserve the audit event without embedding raw evidence. |
| Corrupt an artifact, skip a sequence or introduce an unsupported schema | Reject corruption and version mismatches. Record a gap for missing trace sequence numbers. |
| Terminate the coordinator after commit | Reconcile by the durable ledger, fence stale owners, preserve evidence and clean up only owned resources. |

**Evidence package** Include the signed manifest, client versions, run count, normalized expectations and observed outputs, workload seed, independent counts, assertion failures, cancellation and cleanup records. A retry cannot erase an earlier failure. The integration owner accepts the milestone after all outcomes match and the manifest verifies against the recorded candidate.

GitHub Actions attests the manifest after the checks pass on `main`. Download the checked `integration-evidence` archive and verify it using the full tested commit from the workflow run. Run the commands from the extracted archive.

```sh
gh attestation verify m4-manifest.json --repo n0um3n4/alchemy \
  --signer-workflow n0um3n4/alchemy/.github/workflows/ci.yml \
  --source-ref refs/heads/main --source-digest "$tested_commit" \
  --deny-self-hosted-runners
jq -r '.evidence_sha256 | to_entries[] | "\(.value)  \(.key)"' m4-manifest.json \
  | sha256sum --check
```

Record the accepted commit, manifest digest and workflow run in the integration evidence. The [production runbook](production.md) governs package signatures and independent release approval.
