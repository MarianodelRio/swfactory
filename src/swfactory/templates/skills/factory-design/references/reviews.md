# Verification, complexity and review of each task

Every AC says how it is verified: a command `swfactory task verify` runs in the task's workspace
without a shell (pipes, `&&` and redirections go inside `bash -c '...'`; if the repository is used
on Windows, call a test or script directly instead), or `manual` when only a person or a screenshot
can prove it. Tasks have clear boundaries, not micro-steps.

- `{check: test}` shares a configured check; task `verification: {name: "command"}` with
  `{verification: name}` shares a command. Sharing an execution is not proof: confirm the suite
  tests that criterion, and do not repeat a full suite as an AC command.
- With `ci = true` checks in the config, propose `ci_checks: local` on high-risk tasks (data
  migrations, authentication, payments) and say so in the outline.
- `complexity`: `trivial` (implement, check), `normal` (plan, tests first) or `complex` (a Planner
  subagent, small steps).
- `review`: `false` for trivial tasks, `true` otherwise (the config's `[review] mode` can override).
