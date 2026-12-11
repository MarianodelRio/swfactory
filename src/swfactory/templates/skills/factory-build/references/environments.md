# Shared environments and services

Take a lock before touching a declared environment that is shared between tasks, or not confirmed
safe (`agent_may_act_freely` false, `tier = "production"`, or `isolated_from_production` not
`true`): `swfactory env lock <environment> --task <task> --json`. Never use it without the lock.

- Refresh it within its TTL, e.g. at each checkpoint:
  `swfactory env heartbeat <environment> --task <task> --json`.
- Release it as soon as you are done, and before `finish` or `block`:
  `swfactory env unlock <environment> --task <task> --json`.
- On `environment_locked`, retry with growing waits for at most 30 minutes, then block the task and
  tell the person who holds it (`swfactory env status <environment> --json`).
- The lock adds no permission: the person's word and the environment's flags still apply.

Shared services (Compose databases, queues) are started only from the main checkout: from a task
worktree, `docker compose up` recreates the shared container with paths that break when the
worktree is removed. If one is down, tell the person.
