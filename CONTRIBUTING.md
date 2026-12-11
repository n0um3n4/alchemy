# Contributing to Alchemy

## Work in small, reviewable changes

1. Choose a story from [the roadmap](ROADMAP.md) or a product plan. Check dependencies. Start from current `main` and use one short-lived branch per coherent story that changes the repository, such as `feat/ack-1.2-commit-barrier`. Read-only work needs no branch.
2. Draft a [proposal](docs/templates/RFC.md) for a public API, new service, execution permission, storage or correctness change. Capture the decision and rejected alternatives with an [ADR](docs/templates/ADR.md). Obtain review from each affected owner.
3. Start with a failing example or a measurable baseline. Implement the smallest coherent behavior, followed by a negative case, recovery test and documentation. Separate unrelated refactors.
4. Keep each commit focused on one coherent, buildable change and run its relevant checks. Use a [Conventional Commit](https://www.conventionalcommits.org/en/v1.0.0/) subject in the form `<type>[optional scope][optional !]: <description>`, such as `test(paradox): cover an unknown retry outcome`. Include the story ID and why the change matters in the body. Reviewers check commit scope and subjects as part of PR review.
5. Run `make fmt` and `make check`. Attach the exact workload and minimized synthetic case. Update the source checkbox only once evidence exists. Regenerate `make backlog` and run `make ci`.
6. Open a pull request with the affected grants, compatibility impact, test commands and rollback. Require passing CI and an independent approval for every PR into `main`. Rebase and merge on GitHub to preserve the individual reviewed commits. Update local `main` and delete the merged short-lived branch. Never rewrite shared history.

## Quality expectations

- Follow the [Rust guide](docs/engineering/rust.md) and [Elixir guide](docs/engineering/elixir.md). Use separate protocol, domain, persistence and external adapter layers when they each have a responsibility.
- Add unit tests for local rules, property tests for ordering and invariants, real integration tests for durability, subprocess tests for MCP, and end-to-end tests for changed workflows. Avoid arbitrary sleeps.
- Make regressions replayable. Keep an old input and show both expected outcomes with identified semantic revisions. Serialize canonical fixtures deterministically.
- Measure before optimizing. A performance change needs comparable builds, runner details, a meaningful workload, errors, distribution and memory measurements.
- Review all dependency terms and include attribution where required. Contribute only original or appropriately authorized work under [The Unlicense](LICENSE).

If you find sensitive data, stop handling it and follow [the disclosure process](SECURITY.md).
