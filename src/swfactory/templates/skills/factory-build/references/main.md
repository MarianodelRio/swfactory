# From main

1. **Providers** (`claude`, `codex`, `antigravity` or `grok`; "gemini", "antigravity" and "agy" all mean
   `antigravity`): "with"/"con" names the lead, "review"/"revisa" the reviewer;
   leave out what was not said (`[agents]` in the config fills it). If no lead is configured either,
   ask once; `task launch` without `--agent` reuses the task's last agent. Models and efforts are
   the repository's (`[models.<provider>]`): if the person names one, offer to change the config.
2. **Tasks**: one id, several, a change (`CHG-12`: its ready tasks) or "all the ready ones" (every
   `ready` task in `swfactory task list --json`). Check each with
   `swfactory task show <task> --json --full` (for one task, the read of "Which mode"). A single task that is not `ready`: explain `reason`
   and stop. Several: show which launch and which not, warn on overlapping `scope`, ask once.
3. For each (mention warnings): `swfactory task claim <task> --json`, then
   `swfactory task launch <task> [--agent <lead>] [--reviewer <reviewer>] --json`. On a model or effort
   error, show `details` and ask. If the agent cannot be launched, ask for another: never replace it
   silently. On `launch_unconfirmed`, never launch again: the person checks whether its terminal opened
   and uses `/factory-status`.
4. Report each launch's `message` (where the agent is) and failures, and stop. With a `command` in the
   answer no terminal was opened: give it complete, to run in any terminal. Uncommitted
   changes in the main checkout do not reach workspaces.

**Changes to a finished task** ("12.1: cambia X", "request changes on 12.1"):
`swfactory task rework <task> --feedback "<their words, complete>" --json`, then launch as in step 3
with the agents in `previous` unless others are named. A `done` task is merged: suggest
`/factory-quick` or a new change.
