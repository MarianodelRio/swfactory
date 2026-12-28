# 0003 — CI confirms `ci = true` checks after an unrelated base update

- Status: accepted
- Date: 2026-12-23

## Context

[ADR 0002](0002-one-freshness-rule.md) sets one rule for what to repeat when the base branch moves:
any incoming behavioral code (`kind = "code"`) repeats `verify` and checks locally while keeping the
review. In repositories with a slow test suite marked `ci = true`, even when `[verify] ci_checks =
"local"` ran that suite locally before the update, an unrelated commit on the base branch forced a
full local re-run before finishing, although the pull request's CI will run the suite on the merged
branch anyway.

## Decision

`[verify] after_update` adds an opt-in `"ci"` mode (default `"local"`, which preserves ADR 0002's
middle row):

- When `[verify] after_update = "ci"`, and `freshness.decide` sees `kind = "code"` only (nothing the task changed or its scope, and no
  dependency manifests, configuration files, migrations, CI workflows, `[approvals.categories]`
  paths, or `[freshness] extra_risky_paths`), a passed or CI-deferred `ci = true` check stays
  valid (`verify: keep`, reason `"the PR's CI confirms"`).
- Checks without `ci = true`, failed or unrun checks, and any `overlap` update still repeat locally.
- `task show --full` (`ci_owed`), `task finish` warnings, the PR body, and `landing` (the
  engine's merge) still treat those kept checks as owed by the PR's CI so the branch is
  not merged without green CI.

## Consequences

- Repositories with required CI on pull requests can opt into `after_update = "ci"` to avoid
  re-running slow `ci = true` suites locally after unrelated base updates.
- Proof for that check on the merged commit moves from before review/finish to the PR's CI before
  merge, which is why `"local"` remains the default and `/factory-init` offers `"ci"` only when CI
  is required on pull requests.

## Amendment (2026-12-28, #477)

`kind = "code"` is now any incoming behavioral code in files the task did not change ([ADR
0002](0002-one-freshness-rule.md), amendment): with `after_update = "ci"`, incoming dependency manifests,
configuration, migrations, CI workflows and `[approvals.categories]` paths the task did not change also
leave `ci = true` checks to the pull request's CI.

