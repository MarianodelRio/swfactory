# Architecture

## Stack

Python 3.11+, `argparse`-based CLI (`swfactory`), standard-library-only HTTP server for the board.
No database — state is plain files under `.factory/state/`. Packaged with `uv` (`uv_build` backend),
published to PyPI via GitHub Actions trusted publishing.

## Modules

- `cli/` — command-line package (`spec.py` for command/group specs and helpers, `registry.py` for the
  explicit command tuple, `dispatch.py` for parser construction, dispatch and output, and one module per command group
  with its specs and thin handlers); no logic lives here.
- `app/landing.py` — merging one pull request safely: one at a time per repository, the base merged
  into the branch if it moved, the CI of the pushed commit awaited, and only that commit merged.
- `app/design.py` — changes: validation, approval/rejection, critiques and the task block of `design.md`.
- `domain/design_model.py` — pure change model (stdlib only; lazy `yaml`): ids, markdown sections, digest,
  cached YAML loading and approval state.
- `store/state.py` — the only module that writes task state files in `.factory/state/`.
- `core/clock.py` — the time format of everything stored or shown (`now`, `iso`, `parse`), UTC.
- `adapters/names.py` — display names of the agent providers.
- `adapters/transcripts.py` — reads the JSONL files agents keep their sessions in (bounded head or tail).
- `store/locks.py` — `swfactory env lock/unlock/heartbeat/status`: exclusive, TTL-based per-environment
  locks in `.factory/state/locks/` for shared declared environments; also the OS locks of
  `task verify` (one per task, and one per slot with `[verify] max_parallel` or `exclusive`, taken
  in the order the verifies asked) and the landing turn.
- `app/task_context.py` — what every task operation needs: the context (main checkout, store, base
  branch), the config, where agents open, the task's workspace and its attempts.
- `app/task_catalog.py` — the approved task catalog, keeping task state in step with design changes,
  task lookup and lead notes.
- `app/task_approvals.py` — sensitive-category approvals (`[approvals.categories]`): touched categories,
  approval state, `wait_approval`, and `approve_category`.
- `app/task_evidence.py` — task verification, CI-mode/deferred checks, freshness projections, and
  manual-evidence freshness checks.
- `app/task_cards.py` — task card summaries (`card_detail`, `card`, `open_rework`, `last_attempt`,
  `verified_count`) and Orca card updates.
- `app/task_execution.py` — running checks and verify environments: readiness, environment variables,
  and evidence folders.
- `app/task_verify.py` — task verification (`task verify`, `--quick`, `--manual`, `--refresh`) and
  evidence recording.
- `app/task_remote_checks.py` — remote checks for tasks: GitHub PR CI, code scanning alerts, and
  environment deploy checks.
- `app/task_views.py` — read-only task views and state/liveness projections.
- `app/task_cleanup.py` — task workspace cleanup: preview, archive hook, removal, and auto-cleanup retries.
- `app/task_merges.py` — task merge detection and recording.
- `app/task_branch.py` — task branch updates, pushes, and repository syncing.
- `app/task_claim.py` — task claiming and workspace creation.
- `app/task_launch.py` — task setup and lead agent launch (`setup`, `launch`, `open_run`).
- `app/task_blocks.py` — task checkpoints, blocks, redesign requests, and unblocking.
- `app/task_recover.py` — task rework and recovery from interrupted or blocked states.
- `app/task_publish.py` — task publishing: branch push, PR creation/merge, CI wait, and proven status.
- `app/task_finish.py` — task finishing: closing gates, scope warnings, and optional auto-publish.
- `app/task_show.py` — task listing and show/brief views (`list_tasks`, `show_task`, `brief_task`).
- `app/task_status.py` — task status, attention notes, and next-step projections.
- `app/review_status.py` — read-only review status, gates, whole-change coverage, and reviewer liveness.
- `app/reviewers.py` — which agent reviews a task and why, and the lead and reviewer choices of a launch.
- `domain/limit_text.py` — a usage limit in words: reset times parsed, shown and described.
- `domain/task_states.py` — the task state machine: transitions, blocked reasons and their guards.
- `app/limits.py` — usage limits: detects them in the agents' transcripts, blocks and unblocks the task
  and says what can be done about it.
- `app/task_resume.py` — `task resume`: the same session or a fresh lead for usage limits, and continuing an
  interrupted task's lead session.
- `app/tokens.py` — a task's tokens by role and kind from its runs' sessions (Claude, Codex, Antigravity), unknown
  when a session cannot be read; cached per file by size and mtime, computed only on `GET /api/tokens`.
- `app/reviews.py` — durable review requests and idempotent delivery by the reviewer.
- `domain/review_policy.py` — one accounting/diagnosis policy for review results.
- `domain/proof.py` — requirement sources, structured review coverage.
- `domain/verification.py` — explicit execution identities and their acceptance/check obligations.
- `adapters/runner.py` — runs one check or AC command: time limit, output saved as it arrives.
- `core/file_policy.py` — shared scope/freshness policy for project memory.
- `app/freshness.py` — one rule for what to repeat when the base branch moved (ADR 0002): `decide(since, head, ...)`
  classifies the files that came in from the base after a piece of evidence (`git.incoming_files`) and says whether
  verify and review are kept or repeated; `app/task_show.py` and `app/task_evidence.py` (verify, checks, finish, `task show`/`update`), `app/reviews.py`
  (the delta) and `app/review_status.py` (`gates`, through `task_context`) use it and keep no classifier of their own. Runs no `git` itself.
- `domain/sensitive.py` — pure: which `[approvals.categories]` a change touches (with the files) and whether an approval
  (commit + digest of those files) still covers them; `app/task_approvals.py` feeds it through `adapters/git.py`.
- `app/memory.py` — `swfactory memory check`: mechanical, read-only checks of project memory.
- `app/sessions.py` — explicit task/session membership and read-only provider metadata discovery.
- `adapters/telemetry.py` — Codex rollout adapter: parses known envelopes, never executes transcript code.
- `app/improve.py` — `swfactory improve extract`/`audit [--installed]`: deterministic evidence for improving
  swfactory itself, from task state + Claude Code/Codex/Antigravity session transcripts.
- `board/` — local board package (empty `__init__.py`):
  - `board/attention.py` — attention items (`needs_you`, `agent_stopped`, approvals, designer state) for tasks, changes, and designers.
  - `board/cache.py` — in-memory `Snapshot` cache and `ETag` hashing (`UNSHOWN` keys excluded).
  - `board/changes.py` — change and idea view models for the Planning tab.
  - `board/collect.py` — collects and assembles the `/api/board` snapshot payload (reusing task rows up to `ROW_SECONDS`).
  - `board/daemon.py` — detached board server lifecycle (`start`, `stop`, `status`, `running`, `open_board`, `TOKEN_HEADER`).
  - `board/details.py` — design text, summary, and task token counts for `/api/design` and `/api/tokens`.
  - `board/page.py` — renders the board HTML page and offline HTML `snapshot`.
  - `board/server.py` — standard-library HTTP server (127.0.0.1, polls `/api/board`, `/api/design`, `/api/tokens`, `/api/timeline`, action routes) and action dispatch (`act`).
  - `board/timeline.py` — run timeline builder for `/api/timeline` and board snapshots.
  - `board/usage.py` — provider usage polling and `UsageCache` for the board.
  - `board/watch.py` — background CI and code-scanning status cache for finished tasks.
  Its HTML/CSS/JS live under `templates/board/`
  (`page.html` skeleton with `/*__PART ...__*/` markers, `styles.css`, and `js/*.js` ordered by
  `board_page.PARTS` in `board/template.py`): add a new UI piece to the matching `js/*.js` module (or register a new one in `PARTS`).
- `board/starts.py` — in-memory start markers for the board: tracks tasks currently starting and
  recent start failures.
- `board/merges.py` — merge checks and `MERGE_WAIT_SECONDS` polling cache for ready-to-merge tasks on
  the board.
- `board/actions/` — declarative POST board action specs (`spec.py`), area modules (`app/design.py`,
  `task.py`, `run.py`, `idea.py`), and registry/dispatcher (`registry.py`) used by `board/server.py`.
- `app/report.py` — `swfactory report`: a redacted, allowlisted, read-only block to paste into a bug
  report (versions, tool and Orca status, repo counts and key names, doctor's problems/warnings);
  home/repo paths, user and host names replaced, secrets masked, replacements counted.
- `app/init.py` — `swfactory doctor`/`init`: the entry points (`doctor`, `build_plan`, `apply_init`,
  `restore`, `install_skill`). For Antigravity it merges one approval hook into `.agents/hooks.json`; it
  reads `AGENTS.md` and `.agents/skills/` by itself. Orca is optional there: its facts and actions appear
  only when it is installed (and the terminal setting allows them). The rest is split by concern:
  `app/init_detect.py` (what `doctor` finds), `app/init_warnings.py` (its warnings and obsolete workarounds),
  `app/init_skills.py` (shipped skill files and their installed state), `app/init_plan.py` (the `Plan` and its
  steps), `app/init_docs.py` (the documentation steps), `app/init_config.py` (the text of `config.toml`),
  `app/init_apply.py` (task workspaces, trust and backups on apply) and `app/init_files.py` (file helpers).
- `app/trust.py` — first-time trust: marks the main checkout as trusted in each installed agent's own
  settings (Claude `.claude.json`, also each Orca account's home; Codex `config.toml`; Antigravity none, since its folder trust is given per launch), minimally, with a
  backup beside the file; also how `doctor` and `report` check it. Reads and writes only those files.
- `app/facts.py` — the repository facts `doctor` reports: projects, commands, CI jobs, Compose services,
  `orca.yaml` hooks and GitHub settings; read-only and masked.
- `app/workspaces.py` — task workspaces: `git worktree add/remove` (through `adapters/git.py`) in `<repo>-worktrees/`,
  `[workspace] copy`, the base branch (`[git] base`, `origin/HEAD`, `main`/`master`), and the setup and
  archive hooks (`[workspace]` or `orca.yaml`, with Orca's environment variables) run through the system
  shell. The launcher runs a run's `setup` hook before its first agent.
- `app/trial.py` — `swfactory init --trial`: the setup hook and the checks in a throwaway workspace
  holding the uncommitted changes, always removed.
- `store/config.py` — loads `.factory/config.toml`, fills defaults, validates known values.
- `domain/language.py` — the few texts swfactory writes in `[language] artifacts` (commits, PR body): English, and Spanish.
- `app/models.py` — Orca's model catalog (its database, then `orca agent models`); turns what a person says ("opus 5.5") into a model id.
- `app/planning.py` — the person's local planning data (ideas, change groups, to-do) for the board's Planning tab.
- `app/quick.py` — `/factory-quick` workflow: start, bug-fix proof checks, project checks, review suggestions, finish and drop.
- `app/quick_records.py` — short local record of `/factory-quick` changes (`<state_dir>/quick.json`), atomic locked read/update, and merge tracking (`record_merges`).
- `adapters/git.py` / `adapters/orca.py` — the only modules that run `git`/`gh` and `orca`, respectively; always
  with argument lists (`adapters/git.py`) or `--json` (`adapters/orca.py`), never a shell string.
- `adapters/terminals.py` — the only module that runs terminal programs; one opener per terminal (Windows Terminal,
  console, Terminal.app, ptyxis, gnome-terminal, konsole, xfce4-terminal, x-terminal-emulator, xterm) with
  `open`/`focus`, `detect`, and `Manual` (opens nothing; `command_line` is what the person runs).
- `core/system.py` — platform differences (locks, atomic replace, finding/running programs, paths, whether
  a process is alive by pid and start time), and the PowerShell quoting of a command (`powershell`).
- `store/critiques.py` — critical-review records in `.factory/state/critiques/CHG-N.json` (the only
  writer): each round's start and result tied to the design's digest, so approving can warn.
- `store/runs.py` — agent run records in `.factory/state/runs/<run_id>.json` (the only writer): who runs
  where, the launcher's and the agent's processes, how it ended, what the agent is doing (from hook
  events). Liveness is the record plus the wrapper's pid and start time, never a terminal.
- `adapters/agents/commands.py` — the command line of each agent program (`claude`, `codex`, `agy`), with their hook settings, to start
  or resume a session; pure, no process is started.
- `adapters/agents/antigravity.py` — what only Antigravity needs: its hooks file and settings for a launch, its hook
  and title events turned into those of `store/runs.py`, and the approval guard.
- `supervisor/launcher.py` — `swfactory agent run --run <id>`: supervises one agent in the terminal it is
  started in (the agent keeps the terminal; Ctrl+C reaches it, not the wrapper), records how it
  ends and serves a token-protected control channel on 127.0.0.1 (`status`, `stop`, `restart`, `reply`) that
  `swfactory agent status|stop|restart|reply` use. `reply` is `restart` with the person's text as the prompt (same
  session, terminal and run id), guarded: only a lead or designer that asks or is idle, only if the sender's
  `expect` event time is still the last, and one request at a time, so of two replies one is delivered. The
  only module that runs agent programs.
- `app/run_control.py` — client half of the launcher: talks to a running supervisor over its control channel
  (`control`, `command`, `stop`, `status`, `reply`) and validates/frames replies (`check_text`, `frame_reply`,
  `reply_refusal`, `reply_error`).
- `app/replies.py` — the person's text to a run's agent from the CLI (`swfactory agent reply`): `launcher.reply` when its launcher is alive, else a new
  run that resumes its session in the old opener (`resume_in_new_run`, shared with `task_resume`). The text is
  never stored: `runs.note_reply` keeps a masked excerpt in the run's `replies`.
- `app/spawn.py` — starts an agent: creates the run record, leaves the real prompt in a private side file
  (`runs/<id>.prompt`, read and deleted by the launcher at its first start; the record keeps only a masked
  copy) and opens a terminal that runs the launcher (`swfactory agent run --run <id>`). Which terminal is the
  `[terminal] open` setting, resolved by `spawn.resolve` to an `Opener`: `orca.OrcaTerminal` (an adapter of
  `orca terminal create`), an operating system terminal from `adapters/terminals.py`, or `terminals.Manual`. The run
  stores `terminal = {"opener", "ref"}`. Lead, reviewer and designer launches all go through it.
- `app/activity.py` — what runs in a task's workspace, for the board and `status`: the task's run records
  (state from the hooks, `needs_you`) and the subagents (the runs' own plus Claude's and Codex's session
  folders). Never asks Orca.
- `entry.py` — the `swfactory` entry point: `swfactory agent-event <event>` (the agents' hook sink,
  silent and fast, implemented in `app/agent_events.py`) is handled here before the CLI is imported;
  everything else goes to `cli.dispatch`.
- `app/agent_events.py` — hook event sink for `swfactory agent-event <event>`.
- `core/output.py` — JSON envelope, exit codes, human formatting, the compact projection of each command's
  data (`Compact` rules on each command spec; `--full` skips it) and `mask_secrets`, shared by every command.
- `store/paths.py` — where the Factory keeps its files, consistent from the main checkout and worktrees.
- `app/sync.py` — keeps the main checkout in step with `origin` (fetch, fast-forward, push approvals).

## Agent providers

Each coding agent is wrapped by an adapter: a subclass of `AgentProvider` (`src/swfactory/adapters/agents/base.py`,
where every default means "nothing") living under `src/swfactory/adapters/agents/` (`claude.py`, `codex.py`,
`antigravity.py`) and registered in `PROVIDERS` in `src/swfactory/adapters/agents/__init__.py` (`names()`, `get()`,
`find()`). `adapters/agents/commands.py` stays a thin facade over the registry.

`AgentProvider` groups its attributes and methods by concern:

- **Identity & install**: `name`, `label`, `program`, `env_var`, `command()`, `probe_version()`, `installed()`,
  `home_dir()`, `has_sessions()`, `installs_first`, `repo_settings_file`, `repo_settings_defaults`,
  `init_templates`, `init_warnings`, `permission_warnings()`, `read_repo_settings()`, `plan_install()`.
- **Launch & prompts**: `chooses_session_id`, `supports_mcp`, `supports_effort`, `launch_args()`, `resume_args()`,
  `prompt_note()`, `warnings()`.
- **Hooks & events**: `hook_settings()`, `prepare_launch()`, `answers_without_run`, `handle_event()`.
- **Conversations & tokens**: `transcript_entries()`, `session_files()`, `subagents()`, `tokens()`, `helper_files()`.
- **Limits & usage**: `limit_sessions()`, `limit_window()`, `usage_args`, `usage_source`, `usage_windows()`.
- **Models**: `accepts_catalog_model()`, `complete_model()`, `resolve_unlisted_model()`.
- **Trust**: `trust_id`, `requires_trust_dir`, `trust_files()`, `trust_key()`, `edit_trust()`, `trust_fix_hint()`.

Core modules must not name a provider: `tests/test_structure.py` (`test_no_new_provider_literals`,
`ALLOWED_PROVIDER_LITERALS`) fails if a provider name literal appears outside `src/swfactory/adapters/agents/`, and
the existing allow-list only shrinks. What is left there is on purpose: `app/improve.py` parses each agent's evidence in
its own format, and `adapters/orca.py` uses Orca's ids for the agents.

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
hosts. `store/config.py`, `app/report.py`, and `app/spawn.py` read opener choices from `adapters/hosts.py`.

Orca implements both ports in `adapters/orca.py`: `OrcaTerminal` wraps `orca terminal create|switch|close` and `orca.ready`,
while `OrcaHost` wraps `show_external_worktrees`, sidebar cards (`update_card` and `CARDS`), PR links
(`link_pull_request`), opening the board URL in an Orca tab (`open_url`), and the agent accounts it manages with
their usage (`accounts`, read by `Context.accounts`, Claude's transcript folders and init's trust facts).

The rest stays Orca-only on purpose: Orca's model catalog (`app/models.py`), `doctor`/`init`/`report`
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
   (`launcher.control`); a run that already ended but knows its session gets a new run whose launcher
   resumes that session (`resume_session`); one with no session keeps the task blocked
   (`--relaunch`). `--relaunch` and `recover --replace` first stop the live runs (`launcher.stop`) and
   check that none is alive. On an interrupted task (or one `in_progress`/`in_review` whose lead run
   finished), `task resume` continues the lead's own session in the same attempt and workspace and
   leaves the task `in_progress`, or `in_review` while its reviews run.
4. Agent states: the launcher gives every start and restart the agent's hooks (`agents.hook_settings`:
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

## Integrations

- **Orca** (optional) — shows the Git-made workspaces (`external-worktree-visibility`), can open the agents'
  terminals (when it is the opener), the sidebar cards (by `path:` selector); reached only via `adapters/orca.py`.
- **GitHub** (`gh`) — PRs, merges, CI status; reached only via `adapters/git.py`.
- **PyPI** — release publishing via GitHub Actions OIDC trusted publishing, no stored token (see
  `docs/releasing.md`).
