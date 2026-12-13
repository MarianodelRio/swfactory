# CI-deferred checks and the environment

- A check with `ci = true` is proven by the PR's CI (its ACs are `deferred`, which counts for
  `finish`). Run it with `--only <check>` only when you need its result now. With `ci_checks` =
  `local` (`task show --full`) it must pass here.
- `environment_not_ready` is not your code: tell the person, with the evidence path. Never start
  shared services from the task's worktree.
