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

The `candidate-advisories` artifact contains the OSV results for the dependency versions in those archives. Run `python3 scripts/check_candidate_advisories.py candidates` to repeat the scan. It sends public package identifiers and versions to OSV and records the manifest digest, query time and returned advisories. [OSV batch API](https://google.github.io/osv.dev/post-v1-querybatch/)

Local builds use the pinned toolchains and locked dependencies. Run `make package-candidates` with a fresh output directory and `make test-candidate-packages` to verify and exercise those exact archives. The hosted attestation conveys build provenance. Review and release approval are recorded independently under the [production criteria](production.md). [Artifact attestation verification](https://cli.github.com/manual/gh_attestation_verify)
