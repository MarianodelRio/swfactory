# Usage limits

The lead or a reviewer stopped at the provider's limit; `limit` has the provider and `resets_at`.
Nothing resumes by itself. Say when it resets and offer, only on the person's request:

- `swfactory task resume <task> --json`: after the reset, the same sessions continue.
- `swfactory task resume <task> --relaunch --json`: after the reset, or once another account is active
  (switched in Orca), the agents are closed, unfinished reviews cancelled and a new lead continues from the
  task's state.

`agent_limited`: still too early. `terminal_still_open`: they close that terminal and retry.
To hand the task to another agent or provider instead: `recover.md`.
