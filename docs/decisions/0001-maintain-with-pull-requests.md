# 0001 — Maintain swfactory with pull requests, not with swfactory itself

- Status: accepted; its bullet on the maintainer's tooling is replaced by [ADR 0004](0004-lead-and-workers.md)
- Date: 2026-12-08

## Context

Until 3.4.0 the maintainer committed directly to `main`, and the repository carried its own
swfactory installation (`.factory/config.toml`, the `factory-*` skills under `.claude/` and
`.agents/`, Codex rules) without using it on itself. With contributors arriving, two ways of working
(direct commits for the maintainer, PRs for everyone else) and an unused self-installation made the
repository harder to read for people and agents.

## Decision

- Every change, the maintainer's included, is a branch and a pull request to `main`, gated by CI (Linux on
  pull requests; macOS and Windows on `main` and releases) and squash-merged by the maintainer.
- The repository does not install or run swfactory on itself. swfactory is dogfooded in other
  repositories; here it is ordinary source code.
- The public repository holds the rules (`AGENTS.md` § Workflow, `CONTRIBUTING.md`, the pull
  request template). How the maintainer automates their own part (issues, designs, builds, reviews,
  releases) is personal tooling kept outside the repository.
- Releases go through a release pull request; the tag is pushed only with the maintainer's explicit
  OK, and publishing to PyPI waits for the maintainer's approval in the `pypi` environment.

## Consequences

- One workflow for everyone; the PR history records every change with its CI result.
- Contributors and their agents see no maintainer-only skills or swfactory state in the repository.
- Changes take a PR round-trip even for the maintainer; small chores may skip the issue.
