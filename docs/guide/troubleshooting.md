# When something goes wrong

Common errors and situations, what they mean and what to do. An error prints a `next` line (the
command or action that fixes it) and at most five details; `--full` prints all of them.

| You see | What it means | What to do |
|---|---|---|
| Exit code other than 0 | The [exit codes](#exit-codes) | See below |
| `unrecognized arguments: --json` | `--json` and `--full` go before the command group or at the end, not between (`swfactory task show X --json`, not `swfactory task --json show X`) | Move the flag |
| The approval is refused with `not_on_base_branch` | Approvals are committed on the base branch | Switch your main checkout to the base branch (usually `main`). From a task workspace, approve or reject yourself in the main checkout (the message gives its path): agents there only block the task and tell you |
| The approval is refused with `commit_failed` | A Git hook or similar rejected the commit | Fix what the hook reports; nothing was approved |
| `git_identity_missing` | Git has no `user.email` | `git config user.email you@example.com` |
| A task stays `pending` although its dependency is finished | The dependency is `to_merge`: not merged yet | Merge its PR (or branch); if it is merged and swfactory can't see it, `swfactory task merged <task> --confirm` |
| A check is `not_run`: "checks run without a shell" | It starts with `cd` or uses a shell operator (`&&`, `;`, …), and checks run without a shell | Move it to a Makefile target or a script, or set its folder with [`cwd`](configuration.md#checks) |
| `verify_running` | That task's `verify` (or a `task update` of it) is already running (the message gives its pid and start time) | Wait for it to finish; if it is stuck, stop that process |
| `git_timeout`, `gh_timeout`, `publish_running`, `no_remote` | A fetch, push or `gh pr` command did not answer in two minutes (git and `gh` never wait for a password); another `publish` of that task (or, for `publish_running`, a `rework` of it) is running; the repository has no `origin` | Check the network and `gh auth status`, then retry; wait for it to end; `git remote add origin <url>` |
| `verify_busy` | With [`[verify] exclusive` or `max_parallel`](configuration.md#verify), no slot was free for this task's `verify` after 60 minutes | Verify again when it has finished; if it is stuck, stop it |
| `environment_not_ready` | The [`[verify] ready`](configuration.md#verify) command failed: no check ran and nothing was recorded | Start the environment (shared services from the main checkout), then verify again; the evidence file shows why it failed |
| A published task stays `to_merge` and `publish` warns that CI failed or is still running | swfactory never merges on red or pending CI | Failed: the agent fixes the task (`rework`) and publishes again. Still running: wait with `swfactory task publish <task> --wait-ci <minutes>`; a requested merge happens by itself once it passes |
| `review_empty_diff` at review | The task's branch changes nothing against the base: the work is already there (for example merged outside swfactory) or nothing was committed | Commit the work; if it is already on the base and you still want it reviewed, `task review <task> --allow-empty-diff` |
| `environment_locked` | Another task holds that environment's lock (`swfactory env lock`) | Retry later with growing waits (up to 30 minutes); `swfactory env status <environment>` says who holds it; then block the task |
| `task wait` answers `pending` | The review has not delivered yet | Run `swfactory task wait <task>` again (`--timeout` 0 to 3600 s, default 300); never read the reviewer's terminal |
| `state_unreachable` | `swfactory` ran in a sandbox (Antigravity's tool sandbox) that cannot see the main checkout's `.factory` | Run the command outside the sandbox (in Antigravity, `BypassSandbox: true`) |
| `task wait` answers `stalled`, or the board says "the reviewer ended without a result" | The reviewer's agent ended or went idle for 45 s without a valid report | Cancel that review and request another, as its `next_step` says; if the agent waits for a permission, answer it in its terminal |
| `review_in_flight` | A review of an older commit or design is still running, or a delta is reserved and you asked for `--whole` | `swfactory task review-cancel <task> --review <id> --reason "…"`, then review again |
| `gates_not_met` at finish | Some closing criterion is missing | The agent fixes each listed item |
| A review is refused with `manual_evidence_stale` | A `manual` criterion has no evidence, or the code changed after it was taken | The agent [renews it](build.md#manual-criteria) (`--refresh --reason`) or checks it again, asking you if needed |
| `launch_unconfirmed` | When opening in Orca, Orca didn't confirm that the agent started | Check the workspace in Orca; if no agent is there, `recover <task>` (Spanish: `recupera <task>`) |
| `orca_unavailable`, `orca_not_running` or `orca_outdated` at launch | `[terminal] open = "orca"` and Orca is missing, closed or too old | Open or update Orca, or set `[terminal] open` to `auto`, a terminal or `manual` |
| `terminal_unavailable` or `no_graphical_session` | `[terminal] open` names a terminal that is not installed, or there is no desktop (SSH) | Install it, set `tmux` (except on Windows), `auto` (falls back to `manual`), or `manual` and run the printed command in any terminal |
| `terminal_failed` | The terminal program could not be started | Set `[terminal] open` to another terminal, or to `manual` and run the printed command |
| `launch_failed` | The agent program could not be started | Check that it is installed and on PATH (`swfactory doctor`), then launch again |
| `proof_missing`, `proof_not_failing`, `proof_still_failing` | A quick fix has no proof: the test was not recorded failing before the fix, or it still fails after it | Write the test, record it failing, fix, then record it passing ([quick changes](build.md#quick-changes-factory-quick)) |
| The PR wasn't opened | `gh` is missing, not logged in, or the remote isn't GitHub | The branch is pushed; open the PR yourself |
| `swfactory doctor` says the repo's skills are older/newer than swfactory | The CLI and the [repo's skills](init.md) are updated separately | Older or missing: run `/factory-init` with no task in progress (on the base branch, or a PR branch if it requires PRs). Newer: `uv tool upgrade swfactory`. Customized ones are kept: review them by hand |
| A workspace was deleted outside swfactory | The card says **Stopped** because the workspace folder no longer exists (`workspace_missing`) | Tell the agent what you want to do with the task |
| `model_unknown`, `model_ambiguous` or `effort_unknown` at launch | Orca's catalog doesn't know a model or effort of `[models.<provider>]` | Set one of the listed ones (`swfactory models`) |
| A usage error at `task review --agent` | The agent is not `claude`, `codex`, `antigravity` or `grok` | Pass one of them, or leave `--agent` out for the task's reviewer |
| `agent_missing` at launch | No lead agent was given and `[agents]` sets none | Say it: "with claude" / "with codex" / "with antigravity" / "with grok" (Spanish: "con claude" / "con codex" / "con antigravity" / "con grok") |
| A task is `blocked` with `usage_limit` | Its lead or a reviewer stopped at the provider's usage limit | After the reset, `swfactory task resume <task>`; or switch accounts (e.g. in Orca) and add `--relaunch` ([usage limits](status.md#usage-limits)) |
| Grok answers `403` with `spending-limit` | The request was billed to API credits, as headless Grok (`grok -p`) is, and the account has none; your subscription is not used up | Use Grok interactively, as swfactory does; for scripts of your own, add API credits |
| A Grok agent shows no state on the board and ignores `AGENTS.md` | Grok does not trust the folder, so it loads no project hooks or instructions; or swfactory's global hook file is missing | Run `/factory-init` (it trusts the repository) and `swfactory doctor` |
| `agent_limited` at resume or review | The provider's active account is still at its limit | Wait for the reset it names, switch accounts and `resume --relaunch`, or review with another agent |
| `terminal_still_open` at `resume --relaunch` | An old agent terminal could not be closed, so nothing was launched | Close it and run it again; if the lead has no recorded terminal, use `recover <task>` |
| A command is refused because the task is `blocked` | Its commands wait until it is unblocked | Resolve the reason, then unblock it (the message says how), or hand it to another agent |
| `workspace_not_clean` at cleanup | The task's workspace has uncommitted files | Commit or discard them in the workspace, or keep it (`--keep`) |
| `workspace_in_use` at cleanup | An agent of the task (lead, reviewer, subagent) is still running in the workspace | Close its terminal or stop it, then clean up again |
| `archive_hook_failed` at cleanup | The archive hook (`workspace.archive`, or the one in `orca.yaml`) failed or timed out, so the workspace was kept | Fix what the message shows and run `swfactory task cleanup <task>` again, or remove it anyway with `--ignore-hook-failure` |
| `design_changed` at approval | The design changed after it was opened on the board (or after the digest passed to `--digest`) | Read the updated design again, then approve |
| `config_invalid` at `task verify` | The task's workspace changed `.factory/config.toml` and the installed swfactory refuses it | Fix the setting named in the message in the workspace's `.factory/config.toml`, then verify again |
| `config_invalid` for `git.cleanup` | `git.cleanup` is now `true` or `false`, replacing `"ask"`, `"always"` and `"never"` | Set `cleanup = true` or `cleanup = false` under `[git]` in `.factory/config.toml` |
| A design is refused because it has `integrate` | The `integrate` field of a design is gone; the execution mode decides how work lands | Remove `integrate` from the design and register or approve again |
| A task is **Stopped** with its PR closed | The PR was closed without merging | Reopen and merge it, or tell the agent what to do with the task |
| An agent stops at "do you trust this folder?" on its first launch | The repository is not trusted in that agent's settings; `swfactory doctor` shows it per agent, with the fix | Run `/factory-init` (it adds the trust, on your confirmation), or set the key `doctor` names by hand, or open the agent in the repository once and accept |
| A model name is not completed to an id | [Orca's model catalog](limits.md) (`agent-model-catalog.db` in its settings folder, `.json` in older versions) couldn't be read (a warning only when agents open in Orca; without Orca names are completed or passed silently); Claude and GPT names still complete to their provider's id scheme, any other name is passed as written | `swfactory models` lists what Orca knows |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Done (`doctor` also answers 0 with `ok: true` when it finds problems: read its `problems`) |
| 1 | The command failed (an error with its `code`, `message` and `next`) |
| 2 | Usage error: a wrong flag or value, or an unknown command (`unknown_command`); `next` suggests the right command or points to `--help` |
| 3 | A precondition is not met (not a Git repository, the wrong branch, a gate not passed) |
| 4 | A conflict: another process holds a lock, or the state moved |
| 5 | Something outside swfactory is unavailable or failed (`git`, `gh`, Orca, a busy board port) |

With `--json` the error is the same envelope on stdout.

## Reporting a bug

Run `swfactory report` and paste its output into the GitHub issue. It is a collapsed block with
the versions of swfactory, Python, your OS, Git, `gh`, `uv`, Orca and the agents, whether
Orca is reachable, the task counts per state, which config keys exist (never their values) and
whether the installed skills are outdated. Your home folder shows as `~` and the repository as
`<repo>`; the user name, host name, remote URL, repository name, config values, task content and
anything that looks like a secret are left out, and the last lines count what was replaced. It
exits 0 even if Orca or the agents are missing (the report records that). It is not
`swfactory doctor`, whose output is for `/factory-init` and is not safe to paste. `--json` gives
the same data.

See also [Blocked tasks](status.md#blocked-tasks) and
[Interrupted tasks and recovery](status.md#interrupted-tasks-and-recovery).

---

← [Previous: Safety rules](safety.md) · [Back to the guide](../guide.md) ·
[Next: Current limits](limits.md) →
