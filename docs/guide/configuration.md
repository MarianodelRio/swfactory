# Configuration: `.factory/config.toml`

Every key of `.factory/config.toml`, shared environment locks, and the environment variables for
external tools.

| Key | Values (default first) | Effect |
|---|---|---|
| `schema_version` | `1` | Config format version; don't edit |
| `[checks]` `<name>` (for example `test`, `lint`, `typecheck`, `build`) | a command, or `{ command, quick, cwd, timeout_minutes, ci, slot }` ([checks](#checks)) | Run by `verify` in the task's workspace; at least one is required to finish a task |
| `verify.timeout_minutes` | `30` | How long one check or acceptance command may run before it is killed and `failed` |
| `verify.exclusive` | `false`, `true` | One task's `verify` runs at a time ([verify](#verify)) |
| `verify.max_parallel` | unset, or an integer of at least 1 | How many tasks' `verify` run at once; wins over `exclusive` ([verify](#verify)) |
| `verify.ready` | unset, or a command or `{ command, cwd }` | Run first by `verify` and `check`; if it fails, the environment is not ready ([verify](#verify)) |
| `verify.ci_checks` | `defer`, `local` | Checks with `ci = true`: left to the PR's CI, or run locally too ([proven by CI](#checks-proven-by-ci)) |
| `verify.after_update` | `local`, `ci` | After an unrelated base update (`kind = "code"`): re-run `ci = true` checks locally, or let the PR's CI confirm them ([verify](#verify)) |
| `review.mode` | `auto`, `always`, `never` | `auto` follows each task's `review` field; `always` / `never` force the review on or off for every task. The 3.x `review.quality` and `review.conformance` are still read (either `always` is `always`, both `never` is `never`); `/factory-init` moves them |
| `review.instructions` | none | Repository file paths (for example `["docs/review-checklist.md"]`) that every review reads and applies; a violation is a `rule` finding |
| `review.max_failed_rounds` | `2` | Applicable failures of the review since the last authorized continuation; `max_rounds` is the older name and is read when this one is absent |
| `memory.paths` | `docs/*.md`, `docs/**/*.md`, `docs/*.rst`, `docs/**/*.rst` | Allowed prose memory destinations; add package docs explicitly |
| `memory.behavior_paths` | `[]` | Documentation files whose changes must also invalidate behavioral checks |
| `git.base` | a branch name | The base branch tasks start from and merge into. Unset: the branch `origin/HEAD` points to, else `main` or `master`, else `base_branch_unknown`. `/factory-init` writes it; Orca's own base ref is not read |
| `workspace.root` | a path, relative to the main checkout or absolute | Where task workspaces (Git worktrees) are created. Unset: `<repo>-worktrees/` next to the repository |
| `workspace.copy` | `[]`, a list of file globs | Untracked files (for example `.env`) copied from the main checkout into each new workspace; missing files are ignored and symbolic links are never followed |
| `workspace.setup` | unset, a command | Run in the workspace before the first agent of it starts (by the launcher, in the agent's terminal). Unset: `scripts.setup` of the repo's `orca.yaml`. If it fails the agent is not started; fix it and run `swfactory task setup <task>`. `swfactory quick start` runs it too, in the quick change's worktree, and fails if it fails. It runs through the system shell (`/bin/sh -c`, or `cmd.exe /d /s /c` on Windows) |
| `workspace.archive` | unset, a command | Run in the workspace before `task cleanup` removes it (120 s limit); a failure refuses the removal unless `--ignore-hook-failure`. `quick finish` and `quick drop` run it too; there a failure only warns. Unset: `scripts.archive` of `orca.yaml` |
| `workspace.port_base` | unset, a port | First port of workspace 1's block of 10 ports; workspace N starts at `port_base + 10 * (N - 1)`. Unset: a block in 20000–29999 chosen per repository ([per-workspace ports](#per-workspace-ports-and-environment-workspaceenv)) |
| `[workspace.env]` | a table of `NAME = "value"` with `{number}`, `{id}`, `{port}`, `{port+1}`..`{port+9}` | Variables given to everything that runs in a task workspace, never in the main checkout ([per-workspace ports](#per-workspace-ports-and-environment-workspaceenv)) |
| `git.code_scanning` | `warn` (default), `block`, `off` | The code scanning alerts a PR adds (open on the PR, not on the base): `warn` shows them in `task publish`, `swfactory status` and the board and merges as usual; `block` stops swfactory's automatic merge and says why (rule, `path:line`, link), and waits or stops while the head commit has not been analysed yet (`pending`); `off` does not read them. Alerts that cannot be read (no permission, code scanning off, `gh` failing) never stop a merge. `/factory-init` asks when the repository uses code scanning |
| `git.ci_fix` | `once` (default), `off` | Automatic CI fix on a failed GitHub Actions PR check: `once` allows one `swfactory task rework <task> --ci` attempt until a person acts (`rework --feedback`); `off` disables `--ci` and points red CI straight to the person |
| `git.cleanup` | `true`, `false` | After a merge: once quiet for 10 minutes, stop the task's idle agents, close their terminals and remove the clean workspace and local branch (retrying on sync or board refresh if kept); `false` leaves them open. Also toggled from the board's **Cleanup after merge** switch; old `"ask"`, `"always"` or `"never"` values fail `config_invalid` |
| `agents.lead` | `""`, `claude`, `codex`, `antigravity`, `grok` | Provider that implements by default; empty means it asks. The board's [⚙ Config](board.md#config-and-usage) overrides this on this computer |
| `agents.reviewer` | `""`, `claude`, `codex`, `antigravity`, `grok` | Provider that reviews by default; empty means the lead's. The board's [⚙ Config](board.md#config-and-usage) overrides this on this computer |
| `agents.mcp` | `"all"`, `"none"`, or a list of server names | Limit MCP servers for Claude Code ([MCP servers](#mcp-servers-agents-mcp)) |
| `[models.<provider>]` `lead`, `reviewer`, `advisor`, `worker` and `<role>_effort` | `""` or a model ("opus 5.5" or its id) and an effort | The models of each role ([models](#models-per-provider)) |
| `board.port` | `8765` | Port of the local board (another free one is used if it is busy) |
| `pilot.max_running` | `2`, an integer `1`–`10` | How many tasks Autopilot runs at once (`in_progress`, `in_review`, `blocked`, `interrupted`, and starts in flight); `/factory-init` proposes it from cores and memory, and `.factory/state/pilot.json` can override it locally |
| `terminal.open` | `auto` | Where agents open: `auto` (Orca when it is installed and running, else your system's terminal, else `manual`), `orca` (Orca is required), a terminal's name (`windows-terminal`, `console`, `macos-terminal`, `ptyxis`, `gnome-terminal`, `konsole`, `xfce4-terminal`, `x-terminal-emulator`, `xterm`, `tmux`) or `manual` (nothing opens: the command prints, `swfactory agent run --run <id> --repo <folder>`, to run in any terminal and folder, such as SSH or an IDE's). A run stays waiting for you to start it for 24 hours. A relaunch or a resume after a usage limit keeps the previous run's terminal kind (Orca, a terminal or manual) while it is still usable, whatever the setting now says. `swfactory agent open <run>` opens a terminal again for a run nobody started. `/factory-init` writes it explicitly (`auto`) so the knob is visible; `swfactory doctor` shows what it resolves to |
| `orca.min_version` | `1.4.244` | Oldest Orca swfactory accepts |
| `[[environments]]` | `name`, `tier`, `isolated_from_production`, `agent_may_act_freely`, `deploy_check`, `deploy_command`, `start_command`, `stop_command`, `reset_command` | Named environments this repository actually has (0..N); `tier` is only a suggested default — an agent may act unattended only when `agent_may_act_freely` is explicitly set, or `isolated_from_production` is explicitly confirmed on a non-`production` environment, never inferred from `tier` alone |
| `[approvals.categories.<name>]` | `description`, `paths`, `content_patterns` | A change touching these paths (and, if given, matching one of these content patterns) blocks `task finish` until `task approve-category` records this specific category's approval, independent of the task's design approval. `task show` lists the categories a task touches (`sensitive`, with the files) while the agent works. An approval keeps the commit and a digest of only the files that triggered the category: it ends when one of them changes, and approving again replaces it. A category the task does not touch is refused |
| `language.artifacts` | `en`, or another language code or name | Language of what agents write: commits, PR titles and bodies, designs (headings stay in English), docs, memory, decisions and card comments. `task show --full` reports it as `language`, and `/factory-init` names it in `AGENTS.md`. Code identifiers and comments follow the repository's conventions. swfactory itself writes in Spanish (`es`, `es-ES`, `Spanish`, `español`) the approval and rejection commits, the skills-update commit and the PR description; any other language gets English. The board follows it too (English or Spanish; any other language keeps the board in English) |
| `language.person` | defaults to `language.artifacts` (`en` when unset) | Language in which every launched agent writes to the person, in plain functional words without internal file, function, or test names. `/factory-init` asks it with `language.artifacts` as the default, so a repository can keep `artifacts` in English while launched agents answer the person in Spanish |
| `[docs.adr]` | `dir`, `filename_regex`, `superseded_marker` | Where this repository's own architecture decision records live and how to recognize/supersede them; defaults to `docs/decisions/` when unset. Read by `memory check`, reported by `task show --full` as `adr` (agents write new records there, following the existing ones), and followed by `/factory-init`, which then plans no `docs/decisions/index.md` and never deletes the records |
| `init.swfactory_version` | a version | Written by `/factory-init`: the swfactory that last applied; don't edit |
| `init.agent_settings` | `propose` (default), `applied`, `declined` | The answer to [quieter agent sessions](init.md): `declined` stops `/factory-init` proposing them |
| `[templates]` | hashes | Written by `/factory-init` to detect files you customized; don't edit |

`workspace.setup` and `workspace.archive` get the environment Orca gives its own: `ORCA_ROOT_PATH` (the main checkout) and
`ORCA_WORKTREE_PATH` (the workspace), and the same as `SWFACTORY_ROOT_PATH` / `SWFACTORY_WORKTREE_PATH`,
plus `SWFACTORY_WORKSPACE_NAME` and `SWFACTORY_BRANCH`.

With `[terminal] open = "tmux"`, agents open in a new tmux window in the current session when `$TMUX` is set, or in a detached `swfactory` session (`tmux attach -t swfactory`) when outside tmux. Each window's reference records the tmux server pid and window id (`<pid>:<window_id>`), so `focus` and cleanup `close` only act on the same running server.

For how `memory.paths` and `memory.behavior_paths` affect freshness, see [Memory paths and final
review order](../internals/verification.md#memory-paths-and-final-review-order).

## Models per provider

Which model each role runs is decided once per repository (`/factory-init` asks), one table per
provider you use. Launching a task only picks the providers.

```toml
[agents]
lead = "claude"
reviewer = "codex"

[models.claude]
lead = "sonnet 5.5"
lead_effort = "medium"
reviewer = "sonnet 5.5"
advisor = "opus 5.5"
advisor_effort = "high"
worker = "haiku 5.5"
worker_effort = "low"

[models.codex]
reviewer = "sol 6.1"
```

- `lead`: the agent that implements a task (and the one that designs an idea from the board).
- `reviewer`: the review, when that provider runs it. Never the lead's model.
- `advisor`: a stronger model the lead consults on the plan in `complex` tasks, when a problem has
  failed twice, or when it has a real doubt it cannot settle with the code.
- `worker`: subagents for wide reading (`/factory-swarm`).

For Grok, the default model is `grok-4.7`; `/factory-init` suggests `grok-4.7-build-fast` for
`reviewer` and for quick changes, at `medium` effort. `swfactory models` lists what `grok models`
offers, with or without Orca.

```toml
[models.grok]
lead = "grok-4.7"
lead_effort = "medium"
reviewer = "grok-4.7-build-fast"
reviewer_effort = "medium"
```

Every key is optional: empty means the agent's own default, and an effort only counts next to its
model. `task show` reports the lead's `advisor` and `worker` in `models`. The `agents.lead_model`,
`lead_effort`, `reviewer_model` and `reviewer_effort` keys of 3.x are still read, as the models of
the agent set next to them; `/factory-init` moves them here and `doctor` warns until then.

`task launch` and `task review` no longer take `--model`, `--effort`, `--reviewer-model` or
`--reviewer-effort`, and `idea design` no longer takes `--model` or `--effort`: set the models here.
`task verify` reuses the executions already proven for the code as it is; `--force` runs them all
again.

### MCP servers (`[agents] mcp`)

By default, agents swfactory starts keep your configured MCP servers (`mcp = "all"`). To start
Claude Code sessions without MCP servers or with only specific ones from the repository's
`.mcp.json`, set `mcp` under `[agents]`:

```toml
[agents]
mcp = "none"                  # or ["context7", "github"]
```

- `"all"` (default): swfactory passes no MCP flags; your normal MCP servers load.
- `"none"`: Claude Code starts with `--strict-mcp-config` and an empty `--mcp-config`.
- A list of server names: Claude Code starts with `--strict-mcp-config` and only those servers from
  the repository's `.mcp.json`; any listed name not found there is skipped with a warning at launch.

Codex, Antigravity and Grok have no per-session MCP override flag, so they ignore `[agents] mcp` (and
`swfactory doctor` warns once when it is set with them).

## Your own deploy command

If the repository deploys with its own command, declare it per environment:

```toml
[[environments]]
name = "production"
tier = "production"
deploy_command = "make deploy SHA={sha}"
```

After the readiness checks, `/factory-deploy` gives you that command to run yourself, instead of
building a `gh workflow run` line or queuing a workflow. Nothing in swfactory ever runs it.
`{sha}` (the commit), `{ref}` (the base branch) and `{tag}` (the first version tag containing the
commit) are the only placeholders; any other `{name}` makes `swfactory task check-deploy` fail
(and `swfactory doctor` warn), while shell variables such as `${NAME}` are left as written. If
`deploy_command` uses `{tag}` and no version tag contains the commit yet, the deploy step tells you
to tag a release first instead of printing a command with a hole.
`swfactory task check-deploy <task>` also reports it, filled in, under `deploy_commands`.

## Checks

A check is a command, or a table that also says which folder to run it in and how long it may take:

```toml
[checks]
test = "uv run pytest"
lint = { command = "uv run ruff check .", cwd = "apps/backend" }
e2e = { command = "make e2e", timeout_minutes = 60 }
```

`cwd` is relative to the repository root (in `verify`, the task's workspace). It can't be absolute
or contain `..`. A folder that doesn't exist leaves the check `not_run`. The table takes no other
keys than `command`, `quick`, `cwd`, `timeout_minutes`, `ci` and `slot`.

Every check command (`command` and `quick`) receives two environment variables when the base branch
is known: `SWFACTORY_BASE` (the merge-base commit) and `SWFACTORY_CHANGED` (path of a temporary file
with one changed repository path per line, including uncommitted files during `--quick` or
`--dirty`).

Every command has a time limit, a positive number of minutes: the check's own `timeout_minutes`,
otherwise `[verify] timeout_minutes` (default 30), which also applies to acceptance commands. See
[Following a run](build.md#following-a-run).

Checks run **without a shell**. A command that starts with `cd`, or has `&&`, `||`, `;`, `|`, `>`,
`>>`, `<` or `&` as an unquoted word of its own, is not run: it is `not_run`, and `swfactory doctor`
warns about it. Move it to a Makefile target or a script, or use `cwd`. Quoted text
(`pytest -k "a or b"`, `grep "a|b" file`) is an ordinary argument.

### Checks proven by CI

A check your pull requests' CI already runs, such as a slow suite or one that needs a service, can
be left to it, optionally with a faster `quick` command (same `cwd` and timeout) that runs locally:

```toml
[checks]
lint = "make lint"
test = { command = "make test", quick = "make test-affected", ci = true }

[verify]
ci_checks = "defer"   # the default; "local" runs them here too
```

With `defer`, `task verify` skips `ci = true` checks that have no `quick` command and runs `quick`
for those that do (see [Checks left to CI](build.md#checks-left-to-ci)); `swfactory check` skips
`ci = true` checks. A task still runs the full `command` locally when `[verify] ci_checks = "local"`,
when it sets `ci_checks: local` in the design, or when its branch touches a category of
`[approvals.categories]`. Without `ci = true`, a `quick` result is never recorded as evidence:
normal `verify` runs `command`, and `quick` is used only by `task verify --quick`. Declare
`ci = true` only for what the CI really runs on every pull request: swfactory does not read the
workflows. A task that left checks to CI is not merged by swfactory while its PR has no checks at all.

## Verify

```toml
[verify]
exclusive = true
ready = "make db-ready"
```

A task's `verify` never overlaps itself: while one runs, a second one of the same task is refused
with `verify_running`. The operating system releases that lock when the process ends, so a killed
verify blocks nothing.

`max_parallel` limits how many tasks verify at once, for tests that share a database server or slow
each other down: `max_parallel = 2` runs two and makes the rest wait. Left unset, `exclusive = true`
means 1 and otherwise there is no limit; when set, it wins over `exclusive`. Waiting verifies take a
free slot in the order they asked; a verify that was killed, running or waiting, holds nothing. A
waiting `verify` says on stderr which tasks it waits for, since when and its position in the queue
(then every minute), and gives up after 60 minutes with `verify_busy`. `swfactory check` waits in the same queue when it has checks to
run; a `verify` that reuses every result and runs nothing does not wait.

A check with `slot = false` (for example fast lint or typecheck) runs outside the shared verify
slot. Both `verify` and `check` run light checks first without waiting in the queue; if any light
check fails, slot checks are recorded `not_run` and no queue place is taken, and a `verify` or
`check` with only light work never queues.

With a limit, the checks and acceptance commands of `verify` and `check` get `SWFACTORY_JOBS`: the
cores divided by the slots, at least 1. A parallel test runner can use it (in a Makefile,
`pytest -n $${SWFACTORY_JOBS:-4}`). `PYTEST_XDIST_AUTO_NUM_WORKERS` gets the same value unless you
already set it, so that `pytest -n auto` does not use every core in each slot. Without a limit
neither is set.

An older swfactory running at the same time only knows one slot, and counts as holding it.

While a task's verify runs or waits for this turn (with or without a limit), its row in
`task show --json`, `status --json` and the board has `verify_lock`:
`{"state": "running", "since": ..., "step": "test", "elapsed_seconds": 480, "expected_seconds": 1200,
"eta_seconds": 780}` or `{"state": "queued", "position": 2, "behind": "CHG-0012-01", "since": ...,
"expected_seconds": 1200, "eta_seconds": 720}`. `expected_seconds` comes from the task's earlier run
of the same command, else from other tasks'; `eta_seconds` is the time until a running verify ends,
or, for a queued one, the work ahead divided by the slots. Whatever is not known is left out; elapsed time and ETA are in
whole minutes.

`ready` says whether the environment your checks need is up. It follows the [rules of a
check](#checks) (no shell, optional `cwd`) and has 2 minutes. `verify` (in the task's workspace)
and `check` run it before anything else (`verify` only when something has to run); if it exits non-zero, times out or can't run, they fail
with `environment_not_ready`, run no check and record nothing. `verify` saves its output as
evidence and gives the path. swfactory never starts the environment itself.

`after_update` decides what happens to passed `ci = true` checks after `task update` brings in code
from the base branch. With `"local"` (the default), any incoming behavioral code invalidates them
([ADR 0002](../decisions/0002-one-freshness-rule.md)).
With `"ci"`, when the update
brings only unrelated code (`kind = "code"` — no file the task changed),
a passed `ci = true` check stays valid (`verify: keep`, reason `"the PR's CI confirms"`), while
checks without `ci = true` and any `overlap` update still re-run locally. `task show --full`
(`ci_owed`), `task finish`, the PR body and the merge still
track those checks as owed by the PR's CI: swfactory does not merge while that CI fails, runs or cannot be
read. Use it when your CI runs those checks on every pull request; making them required on GitHub also covers
merges made by hand there.

## Shared environments

A declared environment that several tasks would otherwise share (one local Docker Compose stack,
one shared dev database) is taken by at most one task at a time: the lead acquires it with
`swfactory env lock <name> --task <task>` before touching it, keeps it fresh with `env heartbeat`,
and releases it with `env unlock` when done; `swfactory env status <name>` says who holds it. A
stale lock (no heartbeat within its TTL, default 15 minutes) is taken over automatically — nothing
gets stuck forever because an agent died.

## Environment variables and commands

Two environment variables say how to run the external tools when they are not on your `PATH`:
`SWFACTORY_ORCA` (Orca's CLI) and `SWFACTORY_GH` (GitHub's CLI). Each is a path to the program, or
a JSON list of a program and its arguments. On Windows swfactory prefers `orca.exe` to an
`orca.cmd` shim, runs what an npm `.cmd` points to (as with a `codex` installed with npm), and refuses
to pass text that `cmd.exe` would reinterpret to any other `.cmd` or `.bat`.

`SWFACTORY_GROK` does the same for Grok's CLI, and Grok's own `GROK_HOME` moves its folder from
`~/.grok` (hooks, sessions, trust and logs).

### Per-workspace ports and environment (`[workspace.env]`)

Every task or trial workspace gets a stable workspace number (`1`, `2`, ...) when it is created,
kept until the workspace is removed (`task cleanup --keep` keeps it). **The variables follow the
folder**: every hook, `[verify] ready`, check, acceptance command, `swfactory quick` proof, and agent
running inside a task workspace receives them; the main checkout gets nothing, so repository code
and CI must fall back to their own defaults.

- `SWFACTORY_WORKSPACE_NUMBER`: `1`, `2`, `3`, ...
- `SWFACTORY_WORKSPACE_ID`: safe unique name (`swf<6 hex>_<task>`, `[a-z0-9_]`, starts with a
  letter, up to 32 characters) for databases, Compose projects, or cache prefixes.
- `SWFACTORY_PORT_BASE`: first of 10 consecutive free loopback ports (`+0`..`+9`), allocated in
  `20000–29999` by default (or starting at `[workspace] port_base = N` + `10 * (number - 1)`).

Use `[workspace.env]` to map those values to your repository's own variable names (`{number}`,
`{id}`, `{port}`, `{port+1}`..`{port+9}`; `${VAR}` is left alone for the shell, and names starting
with `SWFACTORY_` or `ORCA_` are refused):

```toml
[workspace]
setup = "docker compose up -d --wait"
archive = "docker compose down -v"

[workspace.env]
PORT = "{port}"
DB_PORT = "{port+1}"
COMPOSE_PROJECT_NAME = "{id}"
DATABASE_URL = "postgresql://app:app@localhost:{port+1}/{id}"
```

In Python/pytest, read `SWFACTORY_WORKSPACE_ID` (with a default for the main checkout and CI) to
isolate test databases:

```python
import os

DB_NAME = f"{os.environ.get('SWFACTORY_WORKSPACE_ID', 'app')}_test"
```

Check and acceptance commands run without a shell: on Linux and macOS they are split like a shell
would, on Windows the program is found on `PATH` and gets the rest of the line as Windows programs
expect. Use double quotes in them (`python -c "print(1)"`) so they work everywhere.

---

← [Previous: What lives in your repository](repository.md) · [Back to the guide](../guide.md) ·
[Next: Safety rules](safety.md) →
