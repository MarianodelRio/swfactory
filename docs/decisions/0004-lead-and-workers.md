# 0004 — The maintainer works with a lead session and parallel workers, documented here

- Status: accepted
- Date: 2026-12-23
- Changes: [ADR 0001](0001-maintain-with-pull-requests.md), only its bullet that kept the
  maintainer's tooling outside the repository.

## Context

ADR 0001 kept "how the maintainer automates their own part" out of the repository. In practice the
maintainer works with one agent session that leads several others: it researched, designed, wrote
small assignments, ran workers in parallel, reviewed every diff and landed 26 pull requests in one
afternoon. Kept private, that way of working could not be used by another agent, another machine or
a contributor, and its tools drifted from the repository they serve.

## Decision

- The way of working is documented in [`docs/maintaining.md`](../maintaining.md): the person talks
  with one **lead** session; the lead researches, designs, splits the work into issues, writes
  assignments, runs **workers** (any agent, one worktree each), reviews, opens the pull requests
  and lands them one at a time.
- Its tools live in the repository, agent-neutral and with no personal data: the `dev-*` skills
  under `.agents/skills/` and `scripts/dev.py`. Personal settings stay in a git-ignored
  `.dev.local.toml`.
- Every change still goes through a branch, a pull request, CI and a squash merge (ADR 0001).
  swfactory is still not installed on this repository.

## Consequences

- Any agent that opens the repository can lead or work in the same way; contributors can use it too.
- The tools are reviewed and tested like the rest of the code.
- More files that are not the product: they stay small, and `docs/maintaining.md` is the one text to
  read.
