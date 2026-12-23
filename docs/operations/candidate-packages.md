# Candidate packages

The [candidate packaging workflow](../../.github/workflows/candidate-packages.yml) builds the five packages from local `main` after it is pushed to GitHub. Each archive contains its executable, install instructions, declared dependency inventory, available dependency notices and the synthetic examples it needs. ACKcident includes its lab worker and schema. Synapse includes its lab schema and optional model launcher. The workflow exercises the actual archives independently and records retained evidence after uninstall.

| Archive | Installation instructions |
|---|---|
| ACKcident | [Controller and disposable worker](packages/ackcident.md) |
| Paradox | [Reservation checker](packages/paradox.md) |
| Blackbox | [Offline trace investigation](packages/blackbox.md) |
| Entropy | [Registered source trees](packages/entropy.md) |
| Synapse | [Durable synthetic workflow](packages/synapse.md) |

Use the exact source revision recorded for the tested candidate. Download the packages and separate installation transcripts from its GitHub Actions run. Verify the attested manifest and its archives before unpacking an individual product.

```sh
gh run download "$run" -R n0um3n4/alchemy -n candidate-packages -D candidates
gh attestation verify candidates/candidate-manifest.json -R n0um3n4/alchemy \
  --signer-workflow n0um3n4/alchemy/.github/workflows/candidate-packages.yml \
  --source-ref refs/heads/main --source-digest "$candidate_commit" --deny-self-hosted-runners
python3 scripts/package_candidates.py verify candidates
```

The manifest pins archive digests, member digests, the source commit and compatible MCP and artifact revisions. The inventory records the locked Rust and Hex dependencies resolved for the package build. Each package lists its host prerequisites. Keep the process state outside the unpacked archive so removal preserves evidence.

Download the `integration-evidence` artifact from the push CI run for the same source commit to replay the provenance controls.

```sh
gh run download "$ci_run" -R n0um3n4/alchemy -n integration-evidence -D ci-evidence
python3 scripts/check_candidate_provenance.py \
  candidates ci-evidence/m4-manifest.json "$candidate_commit"
```

The script downloads both public attestations and the trusted roots before running verification in a network namespace. It verifies each manifest under its own workflow policy, then applies the packaging policy to the signed integration manifest. It also checks a mismatched source commit, a changed candidate manifest, and one changed byte in each archive. The changed files exist only in a temporary directory. [Offline attestation verification](https://cli.github.com/manual/gh_attestation_verify)

For a disconnected review, retain the original signed subjects in separate directories and keep each public attestation beside its subject as `attestation.jsonl`. The [M5 review bundle](../engineering/m5-evidence.md#candidate-review-bundle) includes these files. Obtain the trust root independently on a connected host with `gh attestation trusted-root`. Transfer it through a trusted channel and set `trusted_root` to its path outside the bundle. Set `candidate_commit` to the full frozen revision from the review record.

```sh
unshare --user --map-current-user --net \
  python3 scripts/check_candidate_provenance.py "$bundle/packages/candidate" \
    "$bundle/integration/m4-manifest.json" "$candidate_commit" \
    --offline-trusted-root "$trusted_root" --output dist/offline-provenance.json
```

The offline check uses the same workflow and source restrictions and repeats all negative controls. A missing attestation stops the check. Record the root digest and results with the independent review.

Use the same verified packages to repeat installation on the legacy MCP revision. Each server gets a fresh PID and network namespace, and the report records the selected protocol and package digest.

```sh
for product in ackcident paradox blackbox entropy synapse; do
  unshare --user --map-current-user --net --pid --fork --mount-proc --kill-child \
    python3 scripts/test_m2_install.py "$product" --packages candidates \
      --protocol-version 2025-11-25 --output "dist/candidate-installs-legacy/$product.json" || exit 1
done
```

Both installation checks compare the error for an existing reference from another workspace with the error for an absent reference. Synapse also checks a different actor in the same workspace. The checks verify the matching diagnostics and discard the synthetic marker from the exported input frame.

The `candidate-advisories` artifact contains the OSV results for the dependency versions in those archives. Run `python3 scripts/check_candidate_advisories.py candidates` to repeat the scan. It sends public package identifiers and versions to OSV and records the manifest digest, query time and returned advisories. [OSV batch API](https://google.github.io/osv.dev/post-v1-querybatch/)

Read `scan_completed` before interpreting the results. For each package URL in `public_advisories`, `matched_packages` maps the products that list that version in their SBOM to their archive digests. Shared components are queried once. An interrupted scan retains known matches and leaves the remaining coverage unresolved. Check the advisory's applicability to each product with the security reviewer.

Check the effective ACKcident and Synapse roles from the verified archives with PostgreSQL 18 tools.

```sh
unshare --user --map-current-user --net --pid --fork --mount-proc --kill-child \
  python3 scripts/check_candidate_database_roles.py candidates
```

The audit loads both packaged schemas into a disposable, socket-only PostgreSQL instance. It records table and column permissions, role membership, ownership, schema creation privileges, and grant options. The report includes the manifest, archive, and schema digests. [PostgreSQL privilege inquiry functions](https://www.postgresql.org/docs/18/functions-info.html#FUNCTIONS-INFO-ACCESS-TABLE)

Pass `--synapse-baseline "$beta_commit"` to audit the upgrade as well. The script reads the frozen beta schema, applies the three migrations from the verified package in a second disposable instance, and checks the resulting roles against the same policy. The report includes the baseline and migration digests. [Frozen beta source](../engineering/m4-evidence.md#mixed-releases)

Exercise full-volume recovery against the same verified archives on a Linux test host with unprivileged namespaces, the pinned runtime and PostgreSQL tools.

```sh
python3 scripts/test_m5_storage_recovery.py --packages candidates \
  --namespace 'unshare --user --map-current-user --keep-caps --mount --net --pid --fork --mount-proc --kill-child --propagation private'
```

The report at `dist/m5-storage-recovery.json` records the tested manifest, the five executable digests and the recovery outcomes. The drill creates fresh mount and network namespaces and uses temporary data directories.

Replay the Synapse database outage and rollback using the candidate archive and the built M4 beta checkout.

```sh
unshare --user --map-current-user --net --pid --fork --mount-proc --kill-child \
  python3 scripts/test_synapse_outage.py --packages candidates \
    --beta-root /path/to/built-beta --output dist/synapse-packaged-outage.json
```

The drill verifies the archive, launches its frontend and workers and applies its existing additive migrations to a disposable beta database. The report identifies the manifest, archive, executable and migration digests and reconciles the accepted keys after rolling back on both MCP revisions.

Local builds use the pinned toolchains and locked dependencies. Run `make package-candidates` with a fresh output directory and `make test-candidate-packages` to verify and exercise those exact archives. The hosted attestation conveys build provenance. Review and release approval are recorded independently under the [production criteria](production.md). [Artifact attestation verification](https://cli.github.com/manual/gh_attestation_verify)
