# Architecture

## Stack

Python 3.11+, `argparse`-based CLI (`swfactory`), standard-library-only HTTP server for the board.
No database — state is plain files under `.factory/state/`. Packaged with `uv` (`uv_build` backend),
published to PyPI via GitHub Actions trusted publishing.

## Layers

`tests/test_structure.py` enforces a strict layer hierarchy (`LAYERS`, 0 to 8): imports may only
point downward (higher number to lower number) or sideways within the same layer, with zero upward
edges and zero import cycles.

```mermaid
flowchart TD
  entry["entry (8)"] --> cli["cli (7)"]
  cli --> board["board (6)"]
  board --> supervisor["supervisor (5)"]
  supervisor --> app["app (4)"]
  app --> store["store (3)"]
  store --> adapters["adapters (2)"]
  adapters --> domain["domain (1)"]
  domain --> core["core (0)"]
```

### `core/` (layer 0)

Shared primitives; imports only the standard library (and sideways within `core/`).

- `core/clock.py` — UTC time format of everything stored or shown (`now`, `iso`, `parse`).
- `core/file_policy.py` — shared scope/freshness policy for project memory.
- `core/languages.py` — supported board/artifact languages (`LANGUAGES`, `board_language`, `say`).
- `core/output.py` — JSON envelope, exit codes, human formatting, compact projection (`Compact`, `--full`), and `redact_secrets`.
- `core/system.py` — platform differences (locks, atomic replace, finding/running programs, paths, process liveness by pid and start time, PowerShell quoting).

### `domain/` (layer 1)

Pure business rules and state models; may import `core/` and sideways within `domain/`.

- `domain/card.py` — one table from a `why` code and the mode to a card's state word, cause, button and notice.
- `domain/design_model.py` — pure change model (stdlib only; lazy `yaml`): ids, markdown sections, digest, cached YAML loading, and a change's phase.
- `domain/design_parse.py` — pure parsing and validation of `design.md`: acceptance criteria, the task block and a task's parts of the design.
- `domain/artifact_text.py` — texts swfactory writes in `[language] artifacts` (commits, PR body): English and Spanish.
- `domain/limit_text.py` — usage-limit reset times parsed, shown, and described.
- `domain/pilot.py` — pure deterministic Pilot rules (ordered rule table: guard, resume, merge, CI fix, start, backoff/hold, and `next` line).
- `domain/proof.py` — requirement sources and structured review coverage.
- `domain/records.py` — typed record shapes and helpers for task and run data.
- `domain/review_policy.py` — accounting and diagnosis policy for review results.
- `domain/sensitive.py` — pure `[approvals.categories]` matching and approval digest checks.
- `domain/task_states.py` — task state machine: transitions, blocked reasons, and their guards.
- `domain/verification.py` — explicit execution identities and their acceptance/check obligations.
- `domain/why_base.py` — what a `why` is, and the one rule for an agent that needs the person (tasks, designers, the analyst).
- `domain/why.py` — deterministic task explanation (`why` code, text, next step, and actor).
- `domain/why_planning.py` — deterministic change and idea explanations for Planning and `status`.
- `domain/why_steps.py` — which `why` codes belong to the same situation (for Pilot hysteresis) and step-level `agent_closed` messages.

### `adapters/` (layer 2)

External tools, OS terminals, agent CLIs, and session files; may import `core/` and `domain/`.

- `adapters/agents/` — `AgentProvider` port (`base.py`), `PROVIDERS` registry (`__init__.py`), thin `commands.py` facade (pure argv/hook settings, no process started), and provider adapters (`claude.py`, `codex.py`, `antigravity.py`, `grok.py`).
- `adapters/git.py` / `adapters/github.py` / `adapters/orca.py` — the only modules that run `git`, `gh`, and `orca`, respectively; always with argument lists (`adapters/git.py`, `adapters/github.py`) or `--json` (`adapters/github.py`, `adapters/orca.py`), never a shell string.
- `adapters/git_cache.py` — per-operation read-only memoisation scope (`reading()`) for pure Git ref queries.
- `adapters/hosts.py` — registries for `TerminalOpener` (`NAMED`, `AUTO_FIRST`) and `WorkspaceHost` (`HOSTS`).
- `adapters/names.py` — display names of the agent providers.
- `adapters/runner.py` — runs one check or AC command: time limit, output saved as it arrives.
- `adapters/telemetry.py` — Codex rollout parser: parses known envelopes, never executes transcript code.
- `adapters/terminals.py` — the only module that runs OS terminal programs (`WindowsTerminal`, `Console`, `TerminalApp`, `Ptyxis`, `GnomeTerminal`, `Konsole`, `Xfce4Terminal`, `XTerminalEmulator`, `Xterm`, `Tmux`, and `Manual`).
- `adapters/transcripts.py` — reads the JSONL files agents keep their sessions in (bounded head or tail).
- `adapters/workspace_host.py` — `WorkspaceHost` port for optional host decoration around Git worktrees.

### `store/` (layer 3)

Persistent config, paths, locks, and state files under `.factory/`; may import `core/` through `adapters/`.

- `store/config.py` — loads `.factory/config.toml`, fills defaults, validates known values.
- `store/designs.py` — the only reader of a change's files under `.factory/changes/` (`read_change_meta`: design text and digest, approval, rejection).
- `store/json_file.py` — shared locked, secret-masked, atomic JSON state file I/O.
- `store/critiques.py` — critical-review records in `.factory/state/critiques/CHG-N.json` (the only writer).
- `store/locks.py` — exclusive TTL-based per-environment locks in `.factory/state/locks/`, `task verify` OS locks, and landing turn locks.
- `store/paths.py` — where the Factory keeps its files, consistent from the main checkout and worktrees.
- `store/pilot.py` — `pilot.json`, bounded `pilot-log.jsonl` (1000→500 lines, masked), and `locks/pilot.lock` / `locks/pilot.holder`.
- `store/planning.py` — `<state_dir>/planning.json` store I/O (`ideas`, `groups`, `todo`).
- `store/quick.py` — `<state_dir>/quick.json` store I/O (`entries`).
- `store/runs.py` — agent run records in `.factory/state/runs/<run_id>.json` (the only writer); liveness is the record plus the wrapper's pid and start time, never a terminal.
- `store/state.py` — the only module that writes task state files in `.factory/state/`.
- `store/trial.py` — the last `init --trial` in `.factory/state/init-trial.json` (the only writer): what was tried, as a digest, and pass or fail; no output.
- `store/workspace_numbers.py` — per-task workspace numbers, 10-port blocks, and unique IDs in `.factory/state/workspaces.json`.

### `app/` (layer 4)

Application workflows and use cases; may import `core/` through `store/`. Organized into domain
packages plus shared modules directly under `app/`:

- `app/task/` — task lifecycle (`catalog`, `claim`, `launch`, `branch`, `blocks`, `recover`, `resume`, `finish`, `publish`, `merges`, `cleanup`, `show`, `status`, `views`, `cards`), verification and freshness (`execution`, `verify`, `evidence`, `approvals`, `remote_checks`, `freshness` — ADR 0002 incoming-file rule, runs no `git` itself), and landing (`landing`, `pr_body`).
- `app/review/` — managed review reservation and completion (`reviews.py`), prompt assembly (`prompt.py`), freshness/status (`status.py`), and reviewer selection (`reviewers.py`).
- `app/init/` — repository setup and doctor (`init.py`, `detect.py`, `facts.py`, `warnings.py`, `skills.py`, `plan.py`, `docs.py`, `config.py`, `apply.py`, `files.py`, `command_check.py`, `trust.py`, `trial.py`).
- `app/design/` — design workflow (`design.py`) and planning/ideas (`planning.py`).
- `app/quick/` — quick-mode changes (`quick.py`, `records.py`).
- `app/pilot/` — Pilot automation loop (`pilot.py`, `facts.py`, `actions.py`).
- `app/agents/` — agent runs and telemetry (`spawn.py`, `run_control.py`, `replies.py`, `events.py`, `limits.py`, `tokens.py`, `models.py`).
- `app/improve/` — extracting and running `/factory-improve` evidence (`improve.py`, `run.py`).
- Shared modules directly in `app/`: `activity.py`, `env.py`, `memory.py` (`swfactory memory check`), `report.py`, `snapshot.py` (the records `why` and the Pilot pass around), `sync.py`, `task_context.py`, `why.py`, `workspaces.py`.

### `supervisor/` (layer 5)

Process supervision for running agents; may import `core/` through `app/`.

- `supervisor/launcher.py` — `swfactory agent run --run <id>`: supervises one agent in the terminal it is started in, records how it ends, and serves a token-protected control channel on `127.0.0.1` (`status`, `stop`, `restart`, `reply`). The only module that runs agent programs (`claude`, `codex`, `agy`, `grok`).

### `board/` (layer 6)

Local HTTP board server and snapshot assembly; may import `core/` through `supervisor/`.

- `board/server.py` — standard-library HTTP server (`127.0.0.1`, polls `/api/board`, `/api/design`, `/api/tokens`, `/api/timeline`, action routes).
- `board/daemon.py` — detached board server lifecycle (`start`, `stop`, `status`, `running`, `open_board`, `TOKEN_HEADER`).
- `board/collect.py`, `board/cache.py`, `board/changes.py`, `board/details.py`, `board/timeline.py`, `board/usage.py`, `board/watch.py`, `board/starts.py`, `board/merges.py`, `board/audit.py`, `board/pilot.py` — snapshot collection, ETag and gzip caching, stamp-cached design text and task timelines (the timeline reads the tail of `events.jsonl`), token views, usage and CI polling, and the Pilot engine thread.
- `board/jobs.py` — the one thread that asks GitHub and fetches origin (merges, CI, code scanning, deploy checks), so no poll waits for the network. It has no timer: each computed board and each Pilot decision asks it to run what is due (CI after 60 s or a new commit; a merge after 15 s; fetch and records after 60 s). The board shows the last answer meanwhile, so CI can appear a poll or two after the first load.
- `board/actions/` — declarative POST board action specs (`spec.py`), area modules (`design.py`, `task.py`, `run.py`, `idea.py`, `improve.py`, `pilot.py`), and registry/dispatcher (`registry.py`).
- `board/page.py` and `board/template.py` — renders the HTML page and offline snapshot from `templates/board/` (`page.html` skeleton with `/*__PART ...__*/` markers, `styles.css`, `js/*.js` ordered by `PARTS` in `board/template.py`, and `i18n/*.json`).

### `cli/` (layer 7)

Command-line interface; may import `core/` through `board/`. No business logic lives here.

- `cli/spec.py` — `Command` and `Group` specs, `arg(...)`, `OneOf(...)`, `Rule(...)`.
- `cli/registry.py` — explicit `REGISTRY` tuple setting `--help` order.
- `cli/dispatch.py` — parser construction, dispatch, and output formatting.
- Command group modules with thin handlers: `cli/agent.py`, `cli/board.py`, `cli/design.py`, `cli/env.py`, `cli/idea.py`, `cli/pilot.py`, `cli/quick.py`, `cli/repo.py`, `cli/setup.py`, `cli/task.py`.

### `entry.py` (layer 8)

Top-level package entry point (`entry.py`, `__main__.py`); may import any layer. `entry.py` handles `swfactory agent-event <event>` (via `app/agents/events.py`) before `cli.dispatch` is imported so agent hooks stay fast and silent.

## Agent providers

Each coding agent is wrapped by an adapter: a subclass of `AgentProvider` (`src/swfactory/adapters/agents/base.py`,
where every default means "nothing") living under `src/swfactory/adapters/agents/` (`claude.py`, `codex.py`,
`antigravity.py`, `grok.py`) and registered in `PROVIDERS` in `src/swfactory/adapters/agents/__init__.py` (`names()`, `get()`,
`find()`). `adapters/agents/commands.py` stays a thin facade over the registry, and
`adapters/agents/sessions.py` reads each agent's session files in full for `swfactory improve extract`.

`AgentProvider` groups its attributes and methods by concern:

- **Identity & install**: `name`, `label`, `program`, `env_var`, `command()`, `probe_version()`, `installed()`,
  `home_dir()`, `has_sessions()`, `installs_first`, `repo_settings_file`, `repo_settings_defaults`,
  `init_templates`, `init_warnings`, `permission_warnings()`, `read_repo_settings()`, `plan_install()`.
- **Launch & prompts**: `chooses_session_id`, `supports_mcp`, `supports_effort`, `launch_args()`, `resume_args()`,
  `prompt_note()`, `warnings()`.
- **Hooks & events**: `hook_settings()`, `prepare_launch()`, `answers_without_run`, `handle_event()`.
- **Conversations & tokens**: `session_roots()`, `session_files()`, `subagents()`, `tokens()`, `helper_files()`.
- **Limits & usage**: `limit_sessions()`, `limit_window()`, `usage_args`, `usage_source`, `usage_windows()`.
- **Models**: `accepts_catalog_model()`, `complete_model()`, `resolve_unlisted_model()`.
- **Trust**: `trust_id`, `requires_trust_dir`, `trust_files()`, `trust_key()`, `edit_trust()`, `trust_fix_hint()`.
- **Allow rules**: `permission_rules`, `permissions_file()`, `missing_permissions()`, `add_permissions()`.

Core modules must not name a provider: `tests/test_structure.py` (`test_no_new_provider_literals`,
`ALLOWED_PROVIDER_LITERALS`) fails if a provider name literal appears outside `src/swfactory/adapters/agents/`, and
the existing allow-list only shrinks. What is left there is on purpose: `app/improve/improve.py` puts each agent's evidence
together, and `adapters/orca.py` uses Orca's ids for the agents.

## Terminal openers and workspace hosts

Two narrow ports decouple launching terminals and host-side workspace decoration from Orca:

- **`TerminalOpener`** (`adapters/terminals.py`) — opens, and optionally focuses or closes, a terminal running an `argv` in a
  working directory (`name`, `label`, `available()`, `require()`, `open()`, `focus()`, `close()`, `opened_message()`,
  `conversation_message()`). `adapters/terminals.py` holds the OS openers, `Manual`, and `Tmux`; `adapters/orca.py` holds `OrcaTerminal`.
- **`WorkspaceHost`** (`adapters/workspace_host.py`) — what a host adds around a plain Git worktree (`name`, `usable()`,
  `register_repo()`, `update_card()`, `link_pull_request()`, `open_url()`, `accounts()`). Every method defaults to a
  safe no-op; plain Git is what happens when no host is usable.

Both registries live in `adapters/hosts.py` so `adapters/terminals.py`, `adapters/workspace_host.py`, and `adapters/orca.py` do not import each other
(`tests/test_structure.py` forbids import cycles): `NAMED` and `AUTO_FIRST` (with `opener_names()`, `opener()`, and
`is_os_opener()`) for openers, and `HOSTS` (with `host()`, `usable_hosts()`, and the delegation helpers) for workspace
hosts. `store/config.py`, `app/report.py`, and `app/agents/spawn.py` read opener choices from `adapters/hosts.py`.

Orca implements both ports in `adapters/orca.py`: `OrcaTerminal` wraps `orca terminal create|switch|close` and `orca.ready`,
while `OrcaHost` wraps `show_external_worktrees`, sidebar cards (`update_card` and `CARDS`), PR links
(`link_pull_request`), opening the board URL in an Orca tab (`open_url`), and the agent accounts it manages with
their usage (`accounts`, read by `Context.accounts`, Claude's transcript folders and init's trust facts).

The rest stays Orca-only on purpose: Orca's model catalog (`app/agents/models.py`), `doctor`/`init`/`report`
Orca facts and plan actions, `orca.yaml` and `ORCA_*` hook variables, and legacy `orca_id` path handling in
`app/workspaces.py`. Worktree creation/removal (`app/workspaces.py`) and setup/archive hooks remain swfactory's own Git and
shell logic, and nothing reads or sends terminal text.

## Main flows

See [the life of a change](guide/concepts.md#the-life-of-a-change) for the full change lifecycle
diagram (design → approve → build → verify → review → publish → done) and
[what lives in your repository](guide/repository.md) (`.factory/`, `AGENTS.md`, `docs/`).

### Launching and resuming an agent

1. `task launch`, `task review` and `idea design` call `spawn.start`: a run record (`created`), then a
   terminal (the opener `spawn.resolve` picks, see `[terminal] open`) in the worktree running
   `swfactory agent run --run <id>`; a `manual` run opens nothing and the command is returned, and it is
   not called finished until 24 hours pass without a launcher claiming it. The task's attempt stores
   `run` (a review run, `agent_run`; an idea's `designing`, `run`); records from before have `terminal`
   and `operation_id`, which are tolerated and read as liveness "unknown".
2. The launcher claims the run, starts the agent in that terminal and keeps the record current.
   Liveness (status, board, `recover`) is `runs.liveness` of the recorded run, never Orca's terminal list.
3. `task resume` after a usage limit sends `restart` to the launcher of each stopped agent
   (`run_control.control` in `app/agents/run_control.py`); a run that already ended but knows its session gets a new run whose launcher
   resumes that session (`resume_session`); one with no session keeps the task blocked
   (`--relaunch`). `--relaunch` and `recover --replace` first stop the live runs (`run_control.stop`) and
   check that none is alive. On an interrupted task (or one `in_progress`/`in_review` whose lead run
   finished), `task resume` continues the lead's own session in the same attempt and workspace and
   leaves the task `in_progress`, or `in_review` while its reviews run.
4. Agent states: the launcher gives every start and restart the agent's hooks (`commands.hook_settings`:
   Claude `--settings <json>`; Codex `-c hooks.<Event>=...` plus `--dangerously-bypass-hook-trust`), which
   run `swfactory agent-event <Event>` with `SWFACTORY_RUN`/`SWFACTORY_STATE` in the environment.
   `runs.record_event` turns them into `agent_state` (`starting`, `working`, `waiting`, `asking`, `idle`, `limited`,
   `error`, `ended`), `last_message`, `notification` and `subagents`. The hook command is one shell command:
   POSIX `shlex.join`; on Windows PowerShell (Claude, `"shell": "powershell"`) and `cmd.exe` (Codex,
   `commandWindows`). A hook never prints and never fails. Codex's `-c hooks.<Event>` replaces any hooks the
   user has configured for that event in that launch.
5. The board's "Open terminal" and a relaunch use the run's own opener: `spawn.focus` asks that opener to focus
   the reference stored in the run (`orca terminal switch` for Orca; best effort for an OS terminal, which may
   answer that it cannot; a manual run says where to run it again). Orca needs to be installed only when it is
   the opener: `orca.ready` (short probes, cached for 30 s) decides whether its extras (cards, PR links,
   showing the workspaces, the board's browser tab) are tried at all, and they stay best effort.

### How prompts reach agents and run records

Prompts for lead, designer, and analyst runs are assembled with `spawn.launch_prompt`; reviewer prompts
are built in `app/review/prompt.py` from `templates/roles/reviewer.md` and `templates/prompts/reviewer.md`.
`spawn.start` writes the unmasked prompt to `runs/<id>.prompt`, which the launcher (`supervisor/launcher.py`)
reads and deletes on first launch. If a prompt exceeds `runs.PROMPT_LIMIT` (24 KiB), `store/runs.py`
(`deliverable_prompt`) writes a masked copy to `runs/<id>.prompt.md` and passes the agent a pointer;
otherwise the adapters pass the prompt as a command-line argument.

Each run record (`runs/<id>.json`) stores the masked `prompt`, `prompt_digest`, and `swfactory_version` at
creation. When the run finishes, `supervisor/launcher.py` calls `app/agents/tokens.py` (`session_tokens`) to
store the `tokens` counts on the record so they survive later session deletion.

## Integrations

- **Orca** (optional) — shows the Git-made workspaces (`external-worktree-visibility`), can open the agents'
  terminals (when it is the opener), the sidebar cards (by `path:` selector); reached only via `adapters/orca.py`.
- **GitHub** (`gh`) — PRs, merges, CI status; reached only via `adapters/github.py`.
- **PyPI** — release publishing via GitHub Actions OIDC trusted publishing, no stored token (see
  `docs/releasing.md`).
