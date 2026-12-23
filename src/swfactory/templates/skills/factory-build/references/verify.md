# CI-deferred checks and the environment

- A check with `ci = true` is proven by the PR's CI (its ACs are `deferred`, which counts for
  `finish`). If it also declares `quick`, normal `verify` runs `quick` locally (passing records
  `ci` with `quick` evidence; failing fails `verify`). Run the full command with `--only <check>`
  only when you need its full result now. With `ci_checks` = `local` (`task show --full`, including
  when the branch touches a sensitive category), the full `command` must pass here even when
  `quick` is set.
- `swfactory task verify <task> --quick` runs each check's `quick` command (plus non-CI checks
  named with `--only`) for fast iteration: it allows uncommitted code, takes a slot and records no
  evidence.
- `environment_not_ready` is not your code: tell the person, with the evidence path. Never start
  shared services from the task's worktree.
