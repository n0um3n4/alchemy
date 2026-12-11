# Contributing to Alchemy

## Work in small, reviewable changes

1. Choose a story from [the roadmap](ROADMAP.md) or a product plan. Check dependencies. Start from current `main`. Use a short-lived local branch for changes that need isolation, such as experiments or work spanning several commits. A small, self-contained change can stay on local `main`.
2. Draft a [proposal](docs/templates/RFC.md) for a public API, new service, execution permission, storage or correctness change. Capture the decision and rejected alternatives with an [ADR](docs/templates/ADR.md). Obtain review from each affected owner.
3. Start with a failing example or a measurable baseline. Implement the smallest coherent behavior, followed by a negative case, recovery test and documentation. Separate unrelated refactors.
4. Keep each commit focused on one coherent, buildable change and run its relevant checks. Use a [Conventional Commit](https://www.conventionalcommits.org/en/v1.0.0/) subject in the form `<type>[optional scope][optional !]: <description>`, such as `test(paradox): cover an unknown retry outcome`. Include the story ID and why the change matters in the body. Check the diff, commit scope and subjects before integrating the change.
5. Run `make fmt` and `make check`. Attach the exact workload and minimized synthetic case. Update the source checkbox only once evidence exists. Regenerate `make backlog` and run `make ci`.
6. Record affected grants, compatibility impact, test commands and rollback in the change notes as applicable. After checks pass, switch to local `main` and merge the topic with `git merge --ff-only <branch>`. If histories have diverged, replay the topic commits onto a new branch from current `main` and rerun the checks before merging. Delete the merged branch. Push checked `main` after each completed story with `git push origin main`. Never rewrite shared history.

## Quality expectations

- Follow the [Rust guide](docs/engineering/rust.md) and [Elixir guide](docs/engineering/elixir.md). Use separate protocol, domain, persistence and external adapter layers when they each have a responsibility.
- Add unit tests for local rules, property tests for ordering and invariants, real integration tests for durability, subprocess tests for MCP, and end-to-end tests for changed workflows. Avoid arbitrary sleeps.
- Make regressions replayable. Keep an old input and show both expected outcomes with identified semantic revisions. Serialize canonical fixtures deterministically.
- Measure before optimizing. A performance change needs comparable builds, runner details, a meaningful workload, errors, distribution and memory measurements.
- Review all dependency terms and include attribution where required. Contribute only original or appropriately authorized work under [The Unlicense](LICENSE).

If you find sensitive data, stop handling it and follow [the disclosure process](SECURITY.md).
