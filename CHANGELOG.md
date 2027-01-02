# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The public interface covered by semantic versioning is: the `swfactory` commands and their `--json`
output, the files under `.factory/` (`schema_version`), and the skills' names and triggers.

## [Unreleased]

## [4.5.0] - 2027-01-02

### Upgrading

The shipped skills changed (Grok Build as a fourth agent): run `/factory-init` in each repository to
update them. To use Grok, install Grok Build and run `swfactory install-skill` once.

### Added

- On the board, the arrow keys move between the **Planning** and **Development** tabs (Home and End go to the first and last), and Tab reaches only the active one (#698).
- Grok Build can be chosen as an agent for designs, tasks, reviews and quick work, with its mark, models, tokens and quota on the board. (#730)

### Changed

- A task's pull request shows, for each acceptance criterion, the command that proved it, the result and the commit it ran on. (#738)

## [4.4.1] - 2027-01-01

### Fixed

- The board and `pilot status` no longer fail with `KeyError: 'created_at'` while a Claude agent runs with its own MCP config (#712).
- On Windows, reading a task's state while another swfactory process replaces it no longer fails with `PermissionError`: readers wait, as writers already did (#722).

## [4.4.0] - 2026-12-30

### Upgrading

This version removes commands, `status --json` keys and settings that nothing needs any more (see
**Removed**). Scripts that call them must change; old settings in `.factory/config.toml` are ignored,
except a design that still says `integrate`, which is refused. The shipped skills changed: run
`/factory-init` in each repository to update them.

### Added

- Without Orca, the board shows Codex's 5-hour and weekly quota, read from its latest session (so it updates when Codex runs), and the Pilot's **Don't start above** threshold uses it (#187)
- `[[environments]]` `deploy_command` now accepts `{tag}` for the first version tag containing the merged commit, and asks to tag a release first when none contains it yet (#493)
- The board's ⚙ Config lets you choose which agent implements and which reviews on this computer; Autopilot, Start and task launches use it (#504)
- `swfactory doctor` warns when the checks were never tried, changed since the last trial or failed in it, and `/factory-init` always proposes, announces and runs them (#505)
- `swfactory doctor` now reports a `setup_hint` from the root lockfile when `[workspace] setup` is unset, and `/factory-init` proposes it (#539)
- `/factory-init` offers to save allow rules for Antigravity, and with them the agents swfactory launches run `swfactory` and `git add`, `commit` and `switch` outside its sandbox every time without stopping to ask (#542)
- A design now says which acceptance-criterion commands cannot run (a missing script, Makefile target or package script, and more) before you approve it (#548)
- When a review ends, swfactory tells the task's idle lead agent the result and the next step, and the board asks for you when no lead is running (#567)
- Run records keep the prompt digest, the swfactory version and the session's tokens, which survive the agent deleting its session (#652).

### Changed

- Two modes: Copilot (you start tasks and ask to merge them) and Autopilot (starts and merges them); every finished task gets its pull request, and `swfactory task merge <task>` asks to merge one in either mode (#475)
- Code arriving from the base branch is reviewed again only when it changes a file the task also changed; dependencies, configuration or `scope` paths the task did not touch only make it verify again (#477)
- The board no longer stops by itself after a while without visits: it runs until you close it, so Autopilot and requested merges keep working (#483)
- Idle agents no longer pile up: with `git.cleanup` on (now `true`/`false`, default `true`; replace an old `ask`, `always` or `never`), 10 minutes after a merge swfactory stops the task's idle agents and removes its clean workspace; `task cleanup`, a new lead and a CI fix retire them first (#485)
- Every card on the board says one state, has at most one button (Design, Approve, Start, Approve category, Merge) and notifies you only when it needs you; a failed merge shows as Stopped with its reason, and `status --json` reads the same `card` fields (#494)
- Simplified the board header with a two-click mode pill, Autopilot pause/resume button, a Config drawer (quota, theme, browser alerts, parallel tasks, cleanup after merge, and analysis), an Activity dropdown beside the mode pill, and a Quick changes dropdown (#499).
- Cards on the board show their ID, title, one state and at most one button, and ideas are cards with a short title and text; `swfactory idea add --from` now needs a separate `--title` (#500)
- Starting the board in Autopilot now starts it paused until you resume (#511)
- Approving a design is no longer blocked while its designer works: it approves the version you saw, and refuses with `design_changed` if the design has changed since (`design approve --digest` in the CLI) (#517)
- Unknown `swfactory` commands now list the group's real verbs and suggest the closest command or redirect in `next`, while internal `agent` and `agent-event` groups are hidden from `--help` (#521).
- Init proposes better checks: Python tools run through the project's `uv run`, `poetry run` or `pdm run`, tools declared only as dependencies or in their own config file count, the team's `make` or `just` targets come first, and Go, Rust and bun projects get their usual commands (#530)
- The board no longer recomputes every task at once each minute: rows refresh spread over the minute, so a large board stays responsive (#533)
- Activity says board failures in plain, translated words, and a card says when its CI could not be read (#538)
- The board answers clicks at once; GitHub is asked in the background (#540)
- Designers present a short summary in your words before the details, ask you to approve only after you answer it, and title tasks by their outcome; the design critic flags tasks too big for one agent; init keeps `[verify] exclusive` for shared resources and proposes `max_parallel` otherwise (#546)
- Init offers `[verify] after_update = "ci"` (and `quick`) when CI runs the checks on every pull request, even if GitHub does not require them, since swfactory never merges past a failing or running CI; this avoids re-running the whole suite locally each time the base moves (#551)
- The board and `swfactory status` / `task show` ask git each read-only question once per refresh or command, so large boards refresh with far fewer git processes (#580)
- Board refreshes check each running agent once instead of about eight times (each check is a `ps` on macOS), keep their rows for the full 60 s, and spread the sensitive-file checks over several refreshes (#581)
- Commands such as `swfactory --version`, `env status` and the agents' hook calls start faster: each one now loads only what it needs (#591)
- Hiding secrets before every write is about three times faster, which speeds up large state and log writes (#594)
- The board no longer makes a refresh wait for a recompute every 15–60 s when GitHub answered the same as before, and `swfactory status` asks GitHub about the tasks to merge three at a time (#600)
- Boards with many tasks refresh faster: the task list is read once per refresh instead of once per task for the review checks, unchanged task lists and designs awaiting approval are not read again, and agent transcripts are not re-read when unchanged (#615)
- A task whose criteria are left to the PR's CI now says so: "0/1 AC verified · 1 in CI" on its card, "Acceptance criteria · 0/1 · 1 in CI" in the board, with its own mark on each such criterion, and `acceptance.deferred` in the JSON.
- The Tokens panel shows a Codex task's helpers as unknown, with the reason, instead of "—": their tokens are not counted, as a helper's session may repeat the parent's.

### Fixed

- Pilot starts dependent tasks once their dependencies are done, shows a failed or running CI instead of asking to review new code, keeps a merge it set aside, and no longer reports a finished merge as failed or resets the publish time on every try (#466)
- A design cannot be approved while its critical review runs, an agent can no longer record a review verdict without having run a critic, and a task waiting for a requested design change stays blocked until a changed design is approved (#467)
- Validate `deploy_command` only when deploying or running `doctor`, refuse unpushed `quick finish` and unverified `task merged` without `--confirm`, and pass Antigravity's sandbox note to `designer` and `analyst` runs (#468)
- The board no longer claims "Designer needs you" after a design is approved while its designer session is merely idle, keeps Pilot set-aside tasks visible after switching to Copilot, preserves details in Spanish action errors alongside translated messages, and shows recovery actions for closed pull requests (#469).
- Quick changes now create and work in their own worktree on a `quick/<slug>` branch, running the `[workspace] setup` hook there, instead of switching branches in the main checkout, and `quick finish` / `quick drop` remove that worktree once pushed or dropped (#476)
- A merge of the base branch made by hand (such as a resolved conflict) after a task finished is now verified locally before swfactory merges the pull request, and is not merged if that verify fails (#478)
- The board no longer shows "approve" or "designer needs you" while the designer is working or waiting on an open subagent, ignores non-permission designer states after approval, and closes an idle designer once its design is approved (#486)
- Antigravity agents now show as asking or waiting on the board when they call `ask_question`, end a turn with a question, or wait for confirmation (#489)
- Launched agents (lead, designer, reviewer, analyst, and CI fix) are now told in their prompt to write to the person in the language configured under `[language] person` (asked by `/factory-init`, defaulting from `[language] artifacts`) and in plain functional words (#492)
- The board starts on a free port when its configured port is busy, instead of failing (#503)
- `swfactory task verify` now validates a changed `.factory/config.toml` in the task's workspace and fails with `config_invalid` when the installed swfactory refuses it (#506)
- The design skill asks for an explicit "approve CHG-N" reply before approving a design (#507)
- A task can no longer be reworked while it is being published or merged, and a task that changes during a publish is not merged (#518)
- Board background job failures, warnings, and unexpected endpoint errors are now isolated, masked, and logged to `board.log` and the Activity feed (#519).
- Task store locking now validates task IDs before building mutex file paths, preventing path-traversal ids from creating lock files outside `.factory/state/` (#520)
- Reviewers are no longer closed mid-turn right after recording their review, and Antigravity agents are told to search with `grep` when `rg` is missing (#531)
- A task that renames a file now also counts as touching its old name, so a change to that file on the base still reaches its review, scope and approval checks (#549)
- A repository with `[workspace.env]` can review and finish tasks again: they always answered "memory/freshness policy changed: verify again" (#555)
- Board page: an idea is no longer saved twice, a tab left open across a restart says to reload, an open panel keeps its History current, and links, Config and design views recover after errors or late answers (#557)
- The board names a design that is not UTF-8 instead of failing, masks titles, keeps notes with Unicode line separators in History, shows sensitive categories after a new edit, gives a valid snapshot whatever its text, and waits for a running action before it stops (#558)
- `swfactory task claim` now recovers from an orphaned or unreadable claim lock left by an interrupted claim, unreadable claim files raise `state_corrupted` instead of crashing, and `swfactory task cleanup` leaves the worktree before removing it (#559)
- The board's "Cleanup after merge" switch no longer rewrites values in `.factory/config.toml` as `[redacted]`, and keeps the file's permissions and line endings (#560)
- A review requested by an agent running in Antigravity opens its window again on Linux and macOS: the terminal now starts in its own session, so it survives when the agent's command ends (#563)
- `doctor` and init warn about trust and allow rules only for the agents you use, a reviewer whose window never opened says so, the evidence status is posted once per commit, and the board no longer writes a stray line to its log when it stops (#566)
- Masking no longer breaks JSON output or task history when a text ends like `password:`, and it now also hides secret keys, URL passwords with no user or with `@`, `Authorization: token`, npm, Hugging Face, PyPI, Azure and PGP private keys. (#568)
- The setup hook run before the first agent of a task gets the configured passwords and `[workspace.env]` values again, instead of `[redacted]` (#569)
- In an agent's terminal, Ctrl+Z no longer freezes the agent, Ctrl+C ends a hung setup hook, and a reply, restart or resume after `/clear` continues the new conversation, not the one before (#570)
- A quoted `swfactory design "approve"` from an Antigravity agent still asks you; Claude's MCP settings, with any tokens, go in a private file instead of the command line, where other local users could see them; and code scanning reads every open alert, not only the first 100 (#571)
- Init's `--json` keeps every trust and permission item, `design register` accepts a Windows path ending in `\` as `task verify` does, and a comment inside `[templates]` no longer leaves old entries behind on a re-run of init (#575)
- The activity panel names the same designer as the card when both an idea and its change have one: the change's own (#586)
- The design command check names a `Makefile` or `justfile` as it is on disk on macOS and Windows (#588)
- A design with problems now shows as still being designed in `swfactory status`, as on the board, instead of awaiting approval (#603)
- A task waiting on a dependency the Pilot could not start, resume or merge now says so in `swfactory status` and `task show` too, as on the board, instead of "Ready to start" (#612)
- Short task ids such as `1.1` now work in `swfactory pilot retry`, and `report` counts tasks of the repository it was run for. (#618)
- Board page: the change row's Send to To do button now shows it is busy while its tasks are sent, rejected designs open with Space, a design or board read that gets an error page no longer breaks the drawer, and the design drawer's button keeps its place (#619)
- On Windows, a check's environment settings now replace variables whatever their case, and `swfactory init` keeps backslashes in Windows paths when it suggests quiet flags. On Windows and macOS, `board` no longer starts a second board when the same repository path is spelled differently.
- Resumed reviewers now receive the full `review-complete` command, Antigravity's lead instructions match its sandbox note on `git` writes, and `task redesign` checks the composed designer message length up front (#650).
- On Windows, a long prompt for any agent no longer fails to launch; it is handed over in a file. (#656)
- When `swfactory pilot mode autopilot --confirm` or `swfactory pilot continue` starts the board, its message now says that Autopilot starts paused and how to continue it, instead of saying it runs.
- On a phone the board's header fits again: the logo is hidden and the execution mode shows as its coloured dot, so **Planning**, **Development** and ⚙ are no longer cut off.
- A lead running in a sandbox that hides other processes (such as Codex's) no longer sees live reviewers as ended, so it no longer cancels them: on Linux and macOS each run's launcher keeps a lock file that anyone can check.
- When a task's CI fails, its lead fixes it in its own session in both modes; Autopilot only wakes an idle lead with the CI log, or relaunches a closed one, and the card says "The lead fixes the CI." meanwhile.
- The board header no longer shows the text "null" on the Config and Quick changes buttons.
- With `CODEX_HOME` set to another folder, swfactory now finds Codex's sessions, subagents, usage limits and token counts there too (as well as in `~/.codex` and in Orca's Codex accounts).

### Removed

- The Pilot mode, `git.integrate`, `git.pr_on_done` and the `integrate` field of a design are gone: the mode decides how work lands, and a design that still says `integrate` is refused (#475)
- The `[freshness] extra_risky_paths` setting is gone; a config that still has it loads and it does nothing (#477)
- The `board.idle_minutes` setting is gone (#483)
- The separate "needs you" words and card buttons of the board, and the `attention`, `needs_you` and `needs_note` keys of `status --json`: read `card` instead (#494)
- The recovery and terminal buttons left the board (resume, relaunch, recover, unblock, publish, request changes, reject, clean up, open terminal): use chat or the CLI; only Merge stays after a failed merge (#500)
- Commands nothing used are gone: `design group` (use the menu of a feature on the board), `idea edit` and `idea drop` (use the idea's panel on the board), `improve start` (use **Analyze** on the board or `/factory-improve`), `task session-attach` (nothing to do: run records already identify sessions), `agent stop` and `agent restart` (use **Stop** on the board or `task resume`). (#529)

## [4.3.1] - 2026-12-27

4.3.0 was tagged but never published to PyPI: its release checks found the problem below. Upgrade from 4.2.0 straight to 4.3.1 (see 4.3.0 for everything new, and run `/factory-init` in each repository after upgrading).

### Fixed

- The Pilot engine again waits for a fresh board after each action instead of acting on an old one when the refresh is slow (#448).

## [4.3.0] - 2026-12-27

Run `/factory-init` in each repository after upgrading: the skills and roles changed (Pilot mode, the automatic CI fix, ports per workspace, blocked-task suggestions, plain-language summaries).

### Added

- Checks can declare `slot = false` to run outside the shared verify slot: `task verify` and `swfactory check` run light checks first without queuing, record slot checks as `not_run` without taking a queue place if any light check fails, and never queue when only light work remains (#290)
- `swfactory doctor` (and `/factory-init`) now warns per role when an effort is configured for Antigravity, since `agy` ignores effort and uses the model's default (#291)
- In a multi-task change, the last task's review now also reviews the whole change once every other task is `done` (even when the last task has `review: false`): the run records `integration: true`, `task show --full` reports `review_integration`, the reviewer receives the earlier tasks' touched files (or `scope`) and all change criteria to check together without starting as a delta, and `task finish` warns `no review covered the whole change` when parallel last tasks finish without one (#263)
- Account errors from Claude (`oauth_org_not_allowed`, `authentication_failed`, `billing_error`, `account_on_hold`, `cloud_credential_error`) are recorded with `error_kind: "account"` on the run, shown plainly on the board (with **Continue with another agent**, opening Recover on another installed agent while leaving the running agent and its stop-it checkbox to you) and in stalled reviewer reasons (#257)
- Checks can declare an optional `quick` command alongside `command` (both receive `SWFACTORY_BASE` and `SWFACTORY_CHANGED`, a temp file listing changed paths): `swfactory task verify <task> --quick` runs `quick` commands while iterating (no evidence recorded, allows uncommitted changes, takes a slot), and in `defer` mode a `ci = true` check with `quick` runs `quick` locally while leaving the full suite to CI (sensitive categories and `local` mode still force the full command; `finish`, PR body and board card say "related tests passed locally; full suite in CI"). Older swfactory versions reject the `quick` key, so teammates must upgrade before committing it to `.factory/config.toml`; run `/factory-init` to update the skills (#250)
- Opt-in `[verify] after_update = "ci"` (default `"local"`, [ADR 0003](docs/decisions/0003-ci-confirms-after-unrelated-update.md)): when an update from the base branch brings only unrelated code (`kind = "code"`) in a PR flow, passed `ci = true` checks stay valid (`"the PR's CI confirms"`) while non-`ci` checks and any `overlap` update still re-run locally; `task show --full` (`ci_owed`), `task finish` and the PR body name what CI still owes (#264)
- `swfactory init --trial` measures each check's `busy_cores` and `peak_memory_mb` on Linux (`null` elsewhere), `swfactory doctor` reports host `machine` cores/memory and `ci_parallel_tests`, and `/factory-init` uses them to recommend a parallel test runner first and propose `[verify] max_parallel`; run `/factory-init` to update the skill (#281)
- Tasks and reviews record where the reviewer agent came from (`reviewer_source` on the attempt, `agent_source` on the review run, and `review_agent` with a one-line `why` in `task show --json` and board rows); `task launch` warns when it differs from `[agents] reviewer`, and the board card and panel show the reason when the reviewer was not taken from config (#258)
- Open review findings are no longer lost at the end of a task: `task finish` answers `open_findings` (every finding no later review resolved) with a warning each, the lead asks you per finding whether to fix it now, save it as an idea or leave it, and the PR body starts with an "Open findings (not confirmed as fixed)" section; run `/factory-init` to update the skills (#256)
- `[verify] max_parallel` lets that many tasks verify at once, first come first served (unset: one with `exclusive = true`, else unlimited; when set it wins over `exclusive`); the queued ETA divides the work ahead by it, and checks get `SWFACTORY_JOBS` (cores divided by the slots, also as `PYTEST_XDIST_AUTO_NUM_WORKERS` unless already set) (#249)
- The board's **Recover** dialog lets you pick which installed agent to continue with (defaulting to the task's current agent) and sends `agent` in both the preview and confirm `POST /api/tasks/recover` requests, refusing unknown agents (#241)
- Every verify says what it is doing: `verify_lock` (`task show`, `status`, board rows) now also appears without `[verify] exclusive`, with the check running (`step`), `elapsed_seconds`, `expected_seconds` from its earlier runs and `eta_seconds` (for a queued one, the work ahead); board rows gain `checks_failed`; the card shows one plain line (local checks waiting, running or failed, before the review, CI and checkpoint lines) and no longer says *Finished* while a verify runs or waits (#247)
- The board's design viewer opens with a **summary** built from the design (goal, tasks as readable lines, acceptance criteria, status; `summary` in `GET /api/design`) and the full design folded below, and, while **Ask for changes** is offered, lets you build requests item by item (**Drop** / **Change…** on a task, **Change…** on a criterion, **Add a task…** / **Add a criterion…**), editable and removable, sent numbered with your text only when you press it (#225).
- The board can **Unblock** a blocked task and **Recover** one whose lead agent stopped (or whose workspace is gone), explaining first what will happen (a preview that changes nothing: the branch, uncommitted files kept, numbered steps, the approval or running agent that would refuse it); Recover opens a new attempt and starts a new lead, with a "stop the running agent" box when the old one is still alive; `POST /api/tasks/unblock` and `/api/tasks/recover` take `preview: true` (#189)
- One **Message the lead** box in a task's panel on the board: a reply when the lead asks or ended its turn, a note (`POST /api/tasks/note`, as `swfactory task note`, read at its next checkpoint, no interruption) when it is working, the terminal for a permission, and none when it is not running; pending notes are listed under it (#189).
- The board shows Antigravity's Gemini quota from `agy usage --json` in a background cache when Orca is absent (with a 5-minute backoff on failure), and shows unavailable providers such as Claude as `not available` instead of `0%` (#187)
- `swfactory agent reply <run> --stdin` gives your text to a lead or designer that asks or is idle: its agent resumes the same conversation in the same terminal with your answer, with clear refusals (busy, needs its terminal, reviewer, moved on, no session) and only a masked excerpt kept in the run's new `replies` (#183)
- The board answers an agent: a card or idea whose lead or designer asks (or ended its turn) has a reply box (`POST /api/runs/reply`, Ctrl+Enter sends, "Sent · Claude is reading", refusals shown with their reason and nothing sent, permissions stay in the terminal), and the design viewer has a **Designer** section to message the designer even when it asked nothing, with its folded **Conversation**; board rows gain `can_reply` and `event_at` on each agent (#183)
- Approving a design warns when its critical review is still running, left open blockers or saw another version of the design (`swfactory design critique start|result`, `design approve --confirm-critique`, a confirm dialog on the board) (#185).
- A pull request's new code scanning alerts (open on the PR, not on the base) show in `task publish`, `swfactory status` and the board, and `[git] code_scanning = "warn" | "block" | "off"` (default `warn`) sets whether `block` stops the automatic merge; alerts that cannot be read never stop it, and `/factory-init` asks when the repository uses code scanning (#188).
- **Ask for changes** on a design that waits for approval: the Designer box sends your text to the designer (`POST /api/changes/request-changes`, framed as changes and not an approval), the viewer shows "Designer is revising…" and `design approve` and the board's Approve refuse with `design_revising` until its turn ends; `/factory-design` revises the same design, validates it and runs the critical review again; board changes gain `revising` (#183)
- Reject a design from the board, with a reason, and a folded **Rejected** section at the bottom of Planning that lists them (#189).
- **Clean up** on a Done card of the board removes the finished task's workspace and local branch, after a preview that changes nothing (path, branch, archive hook, uncommitted files and the ignored files such as `.env` or `node_modules/` that would be deleted); `POST /api/tasks/cleanup` runs the same code as `task cleanup` and never ignores a failing hook. New refusal, also for the CLI: `workspace_in_use` when an agent (lead, reviewer, subagent) is still running in the workspace; with `[git] cleanup = "always"` such a workspace is now kept after the merge, with a warning to close that agent (#189).
- Auto-merge (`integrate = "merge"`) now blocks merging when code the task touches or depends on arrived from the base since its last passing review, starts a delta review of only those incoming files, and merges once it passes; publishing an already-merged task again succeeds without merging twice (#159).
- The board shows its interface in the repository's language, `[language] artifacts` (English or Spanish for now), and `swfactory doctor` warns when that language has no board translation (#370)
- The reasoning effort set for Antigravity (`models.antigravity.<role>_effort`) is now passed to `agy` as `--effort`, which `agy` honours since 1.1.10; `swfactory doctor` no longer warns that it is ignored (#420)
- Each task workspace gets a unique workspace number, 10-port block, and ID (`SWFACTORY_WORKSPACE_NUMBER`, `SWFACTORY_WORKSPACE_ID`, `SWFACTORY_PORT_BASE`), with optional `[workspace] port_base` and `[workspace.env]` mappings delivered to hooks, checks, readiness checks, proofs, and agents. (#425)
- When a pull request's GitHub Actions CI fails, the lead gets one automatic fix attempt with the failing log (`swfactory task rework <task> --ci`, or **Fix CI** on the board when no lead is running); a second failure goes to the person. Turn it off with `[git] ci_fix = "off"`. (#427)
- `swfactory status` and `task show` say in one line why each task and design is moving or not, and who acts next (a new `why` object in `--json`). Some misleading next steps are fixed: a design-change block now says to approve the design again, and a PR with failed or running CI is no longer "ready to merge". (#431)
- Pilot mode: choose Copilot, Pilot or Autopilot from the board's **Execution mode** button or `swfactory pilot mode`. Pilot starts the tasks in your To do list by itself (up to a number at once that `/factory-init` proposes from your machine), resumes them after a usage limit, opens their pull requests and relaunches the one automatic CI fix; Autopilot (`swfactory pilot mode autopilot --confirm`) also merges finished pull requests one at a time once CI and reviews pass. It never approves designs or sensitive files, nor answers agents. `swfactory pilot status`, `swfactory status` and the Execution mode panel show what it is doing. (#433)
- Cards on the board slide smoothly to their new position when they move (#436)
- History now says which steps you triggered from the board, and every board action leaves one line in the board log (ids and switches only, never what you wrote).
- Add an **Analyze** button on the board header and `swfactory improve start` to launch `/factory-improve` in the main checkout and show when the analyst is working or needs you.
- `swfactory idea add --from <task> [--file <path[:line]>]` records where an out-of-scope idea came from and includes `origin` in `idea list --json`.
- Agents can now open directly in tmux via `[terminal] open = "tmux"`, with focus and window cleanup support.

### Changed

- The lead agent now saves out-of-scope problems it finds while working as ideas (`swfactory idea add`) instead of fixing them or blocking the task, and reports them when finishing; run `/factory-init` in each repository after upgrading (#275)
- The reviewer role now checks asynchronous failure paths and what the person is told, callers and other readers/writers of modified data, each constraint clause by clause (including split constraints), and treats defects that can corrupt or lose data, open permissions, or break an operations script as at least `major`; run `/factory-init` in each repository after upgrading (#259)
- `swfactory task verify` now refuses before queueing or running (`workspace_not_clean`) when tracked behavioral files have uncommitted changes unless `--only` or the new `--dirty` flag is passed (documentation-only edits still run), and `swfactory check` now waits in the same shared verify queue when `[verify] exclusive = true` (#248)
- Designs and their critical review now require failure criteria for asynchronous or deferred actions (including exhausted retries), naming other writers of the data and the process (with credential, network and queue) that runs each write, proving collaborations with real parts, and ending multi-task user flows with an end-to-end reviewed task: run `/factory-init` in each repository after upgrading (#255)
- With `[verify] exclusive`, verifies now run first come, first served (a later one can no longer overtake one that was waiting), the waiting notice says the position in the queue, and `task show --json`, `status --json` and the board show who runs and who waits (`verify_lock`) (#242)
- One rule for what to repeat when the base branch moves (`freshness.decide`, [ADR 0002](docs/decisions/0002-one-freshness-rule.md)): only documentation or Factory records keep verify, checks and review; code that does not touch the task repeats verify and checks but keeps the review; code the task touches, dependencies, configuration or migrations repeat verify and review only what came in (a delta over the incoming files); `task show --json` and `task update --json` gain `freshness`, and `[freshness] extra_risky_paths` adds your own risky paths (#186)
- Sensitive approvals: a task that touches a category says so while the agent works (`task show --json` and the board rows gain `sensitive`, with the files), the card turns amber only when the agent waits for the approval or one expired, the board dialog lists the files and offers only the categories that apply, `approve-category` refuses a category the task does not touch, keeps the commit and a digest of the files that triggered it (it expires when one of them changes; approving again replaces it) and `task wait --approval` lets the agent wait for it (#184).
- Waiting for CI on an up-to-date branch no longer holds the repository's merge turn, the board shows "Waiting for CI" while checks run, and merge-mode tasks with green CI offer Publish (#426)
- The board now shows the unified "why" explanation, tone, tooltip, and drawer callout for every task, change, and idea. (#431)
- The board stays fast with hundreds of tasks: it rereads only what changed, forgets finished tasks, rotates its log, and never hangs on a slow GitHub answer (#448).
- Blocked task cards on the board show what stopped and the agent's suggestion with a single action, design-change blocks link to Planning, and ideas show where they came from.
- When a lead agent stops on a problem, it proposes continuing, setting it aside, or changing the design (`task block --suggest`, `task redesign`), and re-approving the design automatically tells the lead to continue.
- The board no longer has a conversation with agents: no reply boxes, notes or transcripts. A card now lights up when an agent needs you, says what it wants and has one button to open its terminal (or to start a new agent if it is gone). Approving designs and requesting changes stay on the board; `swfactory agent reply` and `swfactory task note` work as before.
- Design, build and status skills now write summaries, status reports, warnings and approval prompts in plain functional terms for a technical product manager rather than internal code paths or jargon.
- Pull request descriptions now open with a plain-language summary (from `swfactory task finish --summary` or the change's goal) and present acceptance criteria, reviews, open findings, and out-of-scope files in a cleaner format for technical product managers.
- Replaced the header usage pills with a compact Usage button and popover showing 5-hour and weekly windows, reset times, and plan per agent.

### Fixed

- Code scanning now reports `pending` until CodeQL has analysed the pull request's head commit, so `[git] code_scanning = "block"` no longer merges before the scan finishes, `task publish` reports it, and the board shows `Code scanning: pending` (#272)
- Critique records no longer allow overwriting an already-recorded round (`critique_already_recorded`), flag and warn when a result is recorded less than 60 seconds after starting (`too_fast`), record `critique` and `confirmed_over_warning` in `approval.json`, and clarify the board's `other_version` warning; run `/factory-init` in each repository after upgrading (#268)
- `swfactory design` commands (`show`, `register`, `critique`, `approve`, `reject`) now refuse a stale copy of a change in a worktree (`design_copy_stale`) and read changes that exist only in the main checkout from there (#269)
- `[git] cleanup = "always"` now closes ended agents' terminals before removing the workspace, retries pending cleanups on sync and board refresh instead of giving up permanently, and keeps merge warnings on the task record to show once on its board card (#271)
- `git.pr_on_done = "always"` with `integrate = "pr"` is now applied by `swfactory task finish` itself (publishing in-process and returning `published`, or a warning and `next_step` if publishing fails) rather than only by skill text; `pr_on_done = "offer"` sets `next_step` to the publish command; and finished `integrate = "pr"` tasks without a PR yet report `unpublished: true` (`task show`, `status`, board rows) and show **Not published** with a **Publish** button (`POST /api/tasks/publish`) on the board instead of *Ready to merge* (#270)
- A failed or limited agent no longer shows as finished once its session ends; `task session-attach --role lead` records the agent of an attempt that had none; `task review` also takes `--reviewer`, as an alias of `--agent` (#254)
- The live code scanning check of a published task reads the alerts at the head of its branch, so commits pushed after `finish` count (#395)
- Masking secrets in JSON text no longer breaks it: a secret-named key with a number is masked as `"[redacted]"`, and `null`, `true` and `false` are kept (#399).
- The board drawer now updates task history and token counts when they arrive, loads history when opened from a `#CHG-…` link, moves keyboard focus into the drawer and keeps field focus rings visible, shows "Board unreachable" if the first poll fails, exposes "Send to To do" on phones, and submits the displayed installed agent in the launch dialog (#400)
- Fixed inaccurate or out-of-order steps in `/factory-quick`, `/factory-status`, `/factory-design`, `/factory-improve`, `/factory-deploy`, and `design_critic.md` so each skill can be followed as written with the current CLI (#401).
- Handle stray run files, corrupt task history bytes, empty commands, multi-line secrets across the output tail cut, missing `board snapshot` folders, config path validation, known `report` keys, and `design critique start --agent` choices cleanly (#402).
- A task id that is not a plain file name (`../x`, `a/b`) is refused with `invalid_task_id` before any task file is read or written.
- On Windows, a symlink loop among session files no longer resolves to the other end of the loop (#408).
- The board header no longer shows "nullUsage" when no usage window is near its limit (#413).
- `--json` is read from the parsed arguments, and goes after a group too (`swfactory task --json list`); `swfactory status` keeps alerts that are not about one task; more errors say what to do next; `design register CHG-1 --slug` is refused; `report` and `task wait` show their warnings (#422)
- Autopilot and auto-merge now merge on repositories without CI instead of waiting forever. Pilot asks for you at once when a lead agent does not start (keeping the automatic CI fix for a later try) or a CI fix cannot be made, retries a branch pushed without a pull request, and a merge noticed twice is recorded once. Pause and Copilot take effect at once, a long action no longer reads as "Pilot stopped", a broken pilot.json is recovered with `swfactory pilot mode copilot`, History says "by the pilot", and the decision log only says what happened. A task the pilot set aside keeps its buttons, has a Retry button (`swfactory pilot retry <task>`) and counts as waiting for you, and Spanish board texts no longer mix in English. (#448)
- The board keeps showing an agent's account or billing error and the "Continue with another agent" option even after the agent's process exits.
- In Spanish, the board now translates a task's history, agent roles and status words, and uses the same word for each idea throughout.
- The board now shows when no agent is fixing review findings or when an agent is waiting for you, labels queued local checks as waiting, and shows local checks before the first checkpoint.
- `swfactory improve extract` reports cost and sessions more accurately: a Claude folder reached through a symlink is counted once, a continued conversation's cost is counted once (its highest reported total), and sessions of Antigravity designers in the main checkout are included. `--since`/`--until` are read as UTC unless an offset is given and the JSON echoes the `window` used; `--all` covers every recorded task.
- The board no longer shows a secret that appears in a design error.
- When the chosen terminal is not available, the hint now lists `tmux` among the `[terminal] open` choices (except on Windows).

## [4.2.0] - 2026-12-21
Run `/factory-init` in each repository after upgrading: the skills and the designer, reviewer and design critic roles changed (recording the critical review, asking for changes, waiting for sensitive approvals, the code scanning question, what to repeat when the base moves).
- Antigravity reviewers are now told in their brief to run `swfactory` commands outside the sandbox (`BypassSandbox: true`) and read diffs one file at a time rather than in full, and `swfactory` no longer passes `--effort` to `agy` (#240)
- Claude Code starts again when `[agents] mcp` is `"none"` or a list of server names: the prompt was read as one more MCP config file (#239)
- A review can mark a change constraint that does not concern the task `not_applicable`, with its reason, instead of claiming it is `satisfied` (#244)
- Small errors in the agents' instructions: the paths of the roles, where the lead finds its session id, the merge steps of `/factory-quick` only when merging, repositories that edit their ADRs, and designs whose tasks must each leave the base branch green (#168)
- A review whose reviewer could not run `swfactory` (an Antigravity sandbox) is no longer lost: the reviewer saves its report in a fixed file and swfactory delivers it once the agent goes idle or ends, and `task wait` stops waiting and says so when the reviewer ended or stalled without a result (`status`, `task show` and the board show "the reviewer ended without a result"). Review ids are now 8 characters long, because models mistyped the long ones. (#160)
- Once a review is recorded or cancelled, its reviewer's agent is closed (never the lead), and `status` lists agents still running for a done task as `lingering_agents`. (#161)
- Running `swfactory` in a sandbox that cannot see the project's state now fails with `state_unreachable` (or `not_a_git_repo` with a hint, when not even Git is visible) and says to run it outside the sandbox (in Antigravity, `BypassSandbox: true`) instead of `task_not_found`; the Antigravity lead is told so when it starts. (#158)
- `swfactory models` and model names read Orca's catalog again when its recent entries are compressed: on Python 3.14 or newer they are decoded, and otherwise swfactory asks `orca agent models` once; an agent that still cannot be read is named in a warning instead of silently showing an older list (#157)
- With `[language] artifacts = "es"`, the approval and rejection commits (`Aprueba CHG-3`), the commit that updates skills in task workspaces and the pull request description are written in Spanish; other languages stay in English (#157)
- `swfactory init --trial` run from a linked worktree now tests that worktree's configuration, `HEAD`, and uncommitted changes instead of the main checkout's base branch, and reports `branch` and `commit` (#166)
- `swfactory task publish --wait-ci <minutes>` now also waits for the PR's CI when the person merges (`integrate = "pr"`, the default): it reports the result in `ci` and in `next_step` (failed: what to rework; still running: publish again; passed: ready to merge) and never merges. (#164)
- `swfactory improve extract` says what a verify reused and its result instead of an empty list, and no longer blames the first swfactory command of a compound command for an error: those go to `swfactory_errors_ambiguous` (#170)
- The board shows Antigravity's 5-hour and weekly quota when Orca reports it, and the warning before starting a task counts it too (#165).
- With `[verify] exclusive = true`, a `task verify` that reuses every result no longer waits for another task's verify; it waits only when it has a check to run (#163).
- Merging the base branch into a task (`task update`) no longer makes the verification and the review stale when it only brings docs, project memory or `.factory/` files; code that comes in, or a conflict you resolve by hand, still does (#162)

## [4.1.0] - 2026-12-19
Run `/factory-init` in each repository after upgrading: the skills, the designer role and the design template changed (question tool, a brief per task, the lead starting from it, waiting once for the review, the advisor only in complex tasks).
- Each task of a design has a `brief` (the goal, what to read first, the pattern to copy, what to avoid): the designer writes it, `design register` and `design approve` warn when it is missing, `task show` gives it with `design_sections` (the parts of the design that concern the task) so the lead no longer reads the whole design by default, and the board opens a task with its brief (or the change's goal), what it touches and what it depends on (#177)
- Ideas can have an optional short title (`swfactory idea add --title`, `swfactory idea edit`, and on the board when creating or editing); the board shows the title on the idea and on the reserved change until the design has its own, and it is passed to the designer (#176)
- The board's task panel has a **Tokens** section, read from the agents' sessions only when you open it: what the task used by role (lead, helpers, reviewers) and by kind (new input, cached read, cache written, output), with a session that cannot be read shown as unknown instead of zero (#180)
- Optional `[agents] mcp` setting in `.factory/config.toml` (`"all"`, `"none"`, or a list of server names from `.mcp.json`) to start Claude Code sessions without unneeded MCP servers (#182)
- On the board, a task moves to In progress as *Starting…* as soon as Start is pressed (for every tab and after a reload), a second Start is refused while it runs, and a start that fails returns the card to its column with the reason in red, until Start is pressed again or it is dismissed (#174)
- The board's task panel shows **History** as a round-by-round timeline of launches, folded checkpoints, verifies with durations, reviews, changes requested, PRs and merge, read from the task's events only when you open it (#179)
- The board shows that a task ready to merge waits for the merge on GitHub (with the pull request's link), asks GitHub about those tasks every 15 seconds so a merge reaches Done within about 20, has a **Check now** button, and says when `gh` cannot be asked (#173)
- The board shows whether an agent is working, asks you something or has finished: a turn that ends with a question (or a question tool) is *Asks you*, with the question, and one that ends with work done is *Finished*; a lead that waits in the background for its review is *Waiting for the review* (#178)
- Alerts of the board are on the card of their task, in its column: amber when it needs you, red for a problem, with the question and **Open terminal**, and the list above the columns is gone; the tab title and notifications also count a design ready to approve and a designer that asks, which are marked in Planning, and a designer that ended no longer shows as running (#175)
- The board's tab is titled `swfactory`, and the logo shows one bar per coding agent in its colour (Claude, Antigravity, Codex) on the board, its tab icon and the README (#202)
- `/factory-init` now asks where agents open (`[terminal] open`), explains how init lands when the base branch requires pull requests and what happens when a design approval push is refused, and `swfactory doctor` warns about configured model ids not listed in Orca's catalog (#167)
- `swfactory improve extract` reads Antigravity sessions (their run records' transcripts: sessions, tokens, tools and swfactory errors, with a gap for a missing transcript), labels any session's role from the run that launched it, and gives the `repo` block for `--tasks` alone (from the tasks' first to last event) (#170)
- The lead waits once for a whole review or a long verify, in the background in Claude Code, instead of waking up every few minutes: `task wait --timeout` accepts up to 3600 seconds (300 by default) and the `next_step` of a review asks for 1800 (#171)
- The lead consults the advisor on the plan only in `complex` tasks, and in any task when it is stuck; no longer before every review (#172)
- `swfactory quick start "<what>" --idea I-N` retires a board idea and records its text in the quick change, and `quick drop` returns that text if the quick change is dropped (#169)
- `swfactory task verify` now runs on a `to_merge` task when `task update` merged code from the base branch and `freshness` says verification must be repeated, updating the recorded evidence while keeping the task in `to_merge` (#243).

## [4.0.0] - 2026-12-16

Orca is now optional: swfactory creates the workspaces with Git, opens the agents in Orca or in any
terminal, and follows them itself. Antigravity joins Claude Code and Codex, the board shows and drives
the agents, and small changes leave a short record with their proof.

**Upgrading from 3.5:** this release has breaking changes (marked **Breaking:**). Follow
[From 3.5 to 4.0](docs/guide/getting-started.md#upgrading) and run `/factory-init` in each
repository. Tasks in flight keep working; nothing in `.factory/` is migrated.

### Added
- **Breaking:** task workspaces are created by swfactory with Git (`git worktree add`), also when Orca is used, in `<repo>-worktrees/<task>-<title>` next to the repository (or under `[workspace] root`). Orca only shows them: swfactory registers the repo and sets `--external-worktree-visibility show`, and cards and PR links use `path:` selectors. The branch is named like the workspace (no `user/` prefix). Orca needs `repo add`, `repo set` and `worktree set` instead of `worktree create`/`show`.
- **Breaking:** the task record keeps `workspace = {path, branch}` (and `workspace.setup` after `task setup`); `task claim` and `task show` give the workspace as its path. Records with the old `orca_id` are still read.
- Antigravity (`agy`) is a third agent, treated like Claude Code and Codex: `/factory-init` adds its approval hook to `.agents/hooks.json` (your other hooks stay) and suggests Gemini models for it, and the board shows it with its own icon. It reads `AGENTS.md` and `.agents/skills/` by itself. See the [current limits](docs/guide/limits.md#antigravity).
- A published task or quick change sets a commit status on its PR, `swfactory/evidence`, with what was proven on that commit; a later commit does not have it. It needs no CI setup and is not counted as CI.
- `swfactory quick` (`start`, `proof`, `check`, `finish`, `drop`, `list`) records `/factory-quick` changes in `.factory/state/quick.json`, verifies failing-then-passing bug-fix proofs, suggests reviews for risky changes, and shows them in a read-only **Quick changes** block on the board's **Development** tab.
- `swfactory agent run --repo <folder>`: the command shown for an agent you start yourself works from any folder, and the board lists that agent in *Needs you* until you start it.
- The board follows and drives the agents, in any terminal: *Needs you* shows what a waiting agent asks; a task's panel has an **Agents** section with each one's state, its conversation, **Open terminal**, **Stop**, **Open again** and **Resume**; **Alerts** (off by default) notifies you when a task starts to need you; and the tab's title counts them.
- Board server routes to inspect and drive supervised runs: `GET /api/conversation?run=<id>` (action-token protected, masked tail of the run's transcript without tool outputs), `POST /api/runs/stop` and `POST /api/runs/open`, plus `can_continue` on each board task row.
- The board has a **Light** / **Dark** button at the top right. Until you choose, it follows your system.
- `/factory-init`, `swfactory doctor` and `swfactory report` work without Orca. Orca's facts and actions appear only when it is installed (the actions also need `[terminal] open` to be `auto` or `orca`); it is a problem only when `[terminal] open = "orca"`. The `agent hooks status` check is gone: `doctor`'s `agents` says which agents are installed. `doctor` and the init plan add `terminal` (the setting and the terminal agents will open in) and `trust`; `report` adds `terminal` and `trust` (a state per agent). `init` writes `[terminal] open = "auto"` to the config.
- First-time trust: the init plan marks the repository's main checkout as trusted for each installed agent that does not trust it yet (items `trust-claude`, `trust-codex`, excludable), so a new repository's first agent does not stop at "do you trust this folder?". On confirmation it sets `projects["<repo>"].hasTrustDialogAccepted` in Claude's `.claude.json` (`$CLAUDE_CONFIG_DIR` or the home folder, and each Orca account's home) and `[projects."<repo>"] trust_level = "trusted"` in Codex's `config.toml` (`$CODEX_HOME` or `~/.codex`), changing nothing else and leaving `<file>.swfactory-bak-<date>` beside it. `doctor` warns, per agent and with the fix, when the repository is not trusted. `init --apply` output adds `trust`.
- New `[terminal] open` setting (`auto`, `orca`, `manual` or a terminal's name) and `swfactory agent open <run>`, which opens a terminal again for a run nobody has started. A `manual` run prints the command to run in any terminal (SSH, tmux, an IDE) and stays waiting for 24 hours.
- Agents swfactory starts carry swfactory's own hooks (Claude `--settings`, Codex `-c hooks.*`), which record their state in the run: *working*, *waiting for you*, *idle*, *usage limit*, *error*, their last message, notifications and subagents. A task with an agent waiting for you is marked **Needs you** on the board, and `swfactory status` says "<task> is waiting for you".
- New `[git] base` (written by `/factory-init`): the base branch is no longer read from Orca; else `origin/HEAD`, else `main`/`master`, else `base_branch_unknown`. `/factory-init` plans `repo set --external-worktree-visibility show` instead of `repo set-base-ref`.
- New `[workspace]` keys: `root`, `copy` (untracked files copied into each workspace), `setup` and `archive` (hooks, falling back to the `orca.yaml` scripts, with `ORCA_ROOT_PATH`, `ORCA_WORKTREE_PATH` and `SWFACTORY_*` variables). Setup runs in the agent's terminal before its first agent and blocks it on failure (`swfactory task setup <task>` retries; `task show` has `setup`); archive runs at `task cleanup` (120 s) and a failure refuses the removal unless `--ignore-hook-failure`.
- Orca's minimum version is now 1.4.244 (was 1.4.229), the release that makes `orca repo set --external-worktree-visibility show` list the worktrees Git creates, which swfactory now relies on.
- `task claim` no longer needs Orca (showing the workspace there is best effort); a failed setup hook shows as "setup failed" with its retry command on the board and in `swfactory status`; the setup hook's output is masked, and it runs in its own process group so closing the terminal stops it.
- Workspace names must be one safe path component, `[workspace] copy` patterns cannot be absolute or contain `..`, and a setup hook runs once per workspace even when several agents start together (the others wait for it).
- `swfactory init --trial` no longer needs Orca: it creates and removes its workspace with Git and runs the setup hook directly.
- New plumbing commands `swfactory agent run|status|stop|restart` and `swfactory agent-event` to supervise an agent in its own terminal and record what it does (run records in `.factory/state/runs/`). The task flow launches agents through them.

### Changed
- The board has a new look: columns you can tell apart, teal for *Ready to merge*, red for buttons that destroy something, a header that fits three agents, and finished features folded in each group. It remembers what you folded and filtered, searches with `Cmd`/`Ctrl`+`K`, folds an agent's tool calls in its conversation, and shows tables, numbered lists and links in designs.
- On the board, a PR whose CI is still running no longer counts in **Needs you** or in the tab's `(N)`; its card and panel say `CI running`.
- **Breaking:** Orca is no longer needed to launch, review or design: `task launch`, `task review` and `idea design` open the agent where `[terminal] open` says (default `auto`: Orca when it is running, else the system terminal, else `manual`). The Orca checks (`orca_unavailable`, `orca_not_running`, ...) happen only with `open = "orca"` or when Orca is the opener; the cards, PR links and "show the workspaces" extras are tried only when Orca is running and no longer warn when it is absent. `board open` uses the system browser without a warning when Orca is absent. Output of `task launch`, `task review` and `idea design` adds `opener` (and `command` for a manual run); `terminal` is the opener's reference (null for a manual one), and the messages name the terminal actually used.
- **Breaking:** the lead, the reviewers and the idea designer are no longer started with `orca agent launch`: swfactory creates a run record and opens an Orca terminal (`orca terminal create`) that runs `swfactory agent run`, which supervises the agent. Orca needs `terminal create` (with `--worktree --command --title --focus`) instead of `agent launch`. `task launch` and `task review` output `run`/`agent_run` and `terminal` (the handle) instead of `operation_id`; `idea design` outputs `run`.
- **Breaking:** state keys: an attempt stores `run` instead of `operation_id` and `terminal`; a review run stores `agent_run` instead of them; an idea being designed stores `designing.run` instead of `designing.terminal`; the board rows have `lead_run` instead of `lead_terminal`. Older records are still read (their liveness is "unknown").
- The skills and the `AGENTS.md` template no longer assume Orca: they say where each agent really is, give you the command when you open the terminal yourself, and offer to resume an interrupted task before launching a new agent. Run `/factory-init` to update a repository's copy of `AGENTS.md`.
- A run record stores `terminal = {"opener", "ref"}` for every opener (`orca`, a terminal's name or `manual`); the board's "Open terminal" and a relaunch use the run's own opener, and the board answers `focused: false` with what to do when that opener cannot focus.
- Whether an agent is alive now comes from its run record, not from Orca's terminals, so status, `recover` and the board no longer need Orca for it.
- `task resume` after a usage limit tells the stopped agents to continue through their launchers instead of typing into the terminals; an agent that ended with a known session is resumed in a new terminal. `task resume --relaunch` and `task recover --replace` stop the running agents themselves instead of asking you to close their terminals. `task resume <task>` now also continues an interrupted task (or one in progress/in review whose lead run finished) by resuming its lead's session in the same attempt and workspace.
- The board no longer reads Orca's hook files or asks `orca worktree ps` / `terminal list`: agent states and subagents come from the run records and the agents' own session folders. The workspace is "missing" when its folder is gone. The board JSON drops `sources.orca`, `sources.hooks` and `orca_error`; each run in a task has `run`, `state`, `status`, `since` and `detail`.
- The real prompt reaches the launcher through a private side file, so a prompt that merely looks like a secret is not altered by the record's masking.

### Fixed
- On Linux, GNOME's screen reader (`/usr/bin/orca`) is no longer taken for Orca: swfactory used to start it, and the computer began to talk.
- `task publish` in `merge` mode no longer merges a PR whose green CI ran before the base moved: it merges `origin/<base>` into the branch, pushes, waits for the CI of that commit and merges only it, one task at a time (`landing.lock`); a conflict leaves the worktree untouched and lists the files in `conflicts`.
- Orca's model catalog is read again: recent versions of Orca keep it in a database. Claude's aliases (`opus`, `sonnet`) are accepted even if the catalog lists only full ids.
- Launches without Orca no longer warn that Orca's model catalog cannot be read (twice per launch); models are still completed, just silently, unless Orca is where agents open.
- `task publish` in `merge` mode no longer merges commits added after the task was finished, which its review never saw: it says so and leaves the PR open. After a conflict, a finished task is published again without `task verify`, which refused it.
- Windows: `claude`, `codex` and other programs installed with npm (a `.cmd`) can be launched: swfactory runs what the `.cmd` points to, so `cmd.exe` never touches the quotes of hooks and prompts.
- Clearer answers when something is missing: a repository without `[checks]`, no agent installed, a `[git] base` that does not exist, a lead agent that ended. Accents no longer disappear from branch names (`Añadir` is `anadir`).

## [3.5.0] - 2026-12-13

**Upgrading from 3.4:** this release has breaking changes (marked **Breaking:**). Follow
[From 3.4 to 3.5](docs/guide/getting-started.md#upgrading) and run `/factory-init` in each
repository. Tasks in flight need one new `task review`; nothing in `.factory/` is migrated.

### Added
- The board adapts to a phone (screens up to 600 px, such as Orca mobile): one column, details as a bottom sheet with the main action pinned, tap-sized controls, and desktop-only actions hidden. Same names and actions.
- `swfactory improve audit --installed` checks the skills installed in the repository: `drifted` (older mark), `customized` (edited), `missing` and `unknown` files, the size and duplicate checks, and the `rules` lines (must/never/always/do not) of the skills, `AGENTS.md` and `docs/conventions.md`.
- `swfactory improve extract --since DATE|COMMIT [--until …]` takes every task that started in the
  window (with or without `--tasks`) and adds a `repo` block: the Claude and Codex sessions of the
  main checkout in it, with first prompt, skills used, Factory files edited, cost and failures.
  Each task session gets a `role` and `attribution` (`registered`, `time_window`, `unknown`); a
  resumed session is marked `continues` and counted once. New per task: `swfactory_errors` (error
  codes seen in Claude transcripts, per command), `verifies` and attempt and review durations. The
  default (compact) answer is a summary without paths. `task verify` now records each execution's
  `seconds`, `exit_code` and `timed_out`.
- `[review] instructions`: repository files (a review checklist, security rules) that every review reads and applies; a violation is a `rule` finding. `/factory-init` asks about them (#35).
- `swfactory task wait <task>`: waits for a review (`--review` is optional, the newest unfinished
  one), `--timeout` up to 600 s (default 300); it answers `pending` or the verdict with the finding
  counts and the unresolved blocker and major ones (`--full`: everything).
- `task review --whole` reviews the whole task diff instead of only the change since the last review.
- `task review --allow-empty-diff`: review a task whose branch changes nothing against the base.
  **Breaking:** without it, that review is refused with `review_empty_diff` instead of passing on an
  empty diff.
- `/factory-init` proposes quieter, cheaper agent sessions for the providers you use (Claude `env` in
  `.claude/settings.json`, `.codex/config.toml`), merged and never overwriting your values; a "no" is
  remembered in `[init] agent_settings`. `doctor --full` reports which values are present and suggests
  quiet forms of pytest, ruff, mypy, npm test and eslint check commands. Run `/factory-init` to update.
- An advisor: `task show` reports the lead provider's `advisor` and `worker` models in `models`; the
  lead consults the advisor after planning, after the same problem fails twice and before the review,
  and `/factory-swarm` workers use the `worker` model.
- `swfactory doctor` reports the repository's `projects` (manifests tracked by git, up to three folders
  deep), the `commands` they offer (Makefile targets, `package.json` scripts, `justfile` recipes), each
  workflow's `ci_jobs`, the `compose` services, the `worktree_hooks` of `orca.yaml` and the `github`
  settings (visibility, merge methods, the default branch's rules and required checks; `null` with a
  warning when `gh` cannot answer). `stack` now includes every project's stack (#46).
- A `[checks]` entry can be proven by the PR's CI (`ci = true`): `task verify` and `swfactory check`
  do not run it (execution `ci`, its criteria `deferred`), `task finish` warns about it and the PR
  body names what its CI proves. `[verify] ci_checks = "local"`, a task's `ci_checks: local` or a
  sensitive category the branch touches run it locally too; `task show` reports `ci_checks` and why.
  The board shows the CI of published tasks (#39).
- Check and acceptance commands have a time limit (`[verify] timeout_minutes`, default 30, or a
  check's own `timeout_minutes`): past it, the command and everything it started are killed and it
  is `failed`.
- Their output can be followed while they run: it is written to the evidence file as it arrives
  (stdout and stderr together, under `--- output ---`), and `task verify` and `check` print its path.
- `swfactory task verify --only <id>[,<id>...]` runs part of the verification (an unknown id lists the
  valid ones). Results kept from an older commit are `stale`, and `task finish` still requires all of
  them on the current one (#40).
- `swfactory doctor` warns when the repository's installed skills don't match this swfactory:
  older or missing (run `/factory-init`), newer (upgrade swfactory) or edited by hand.
  `swfactory report` counts it as `skills_outdated`.
- `swfactory task show --json` includes `design_path`, the absolute path of the design in the main
  checkout; lead agents read the approved design from there.
- `swfactory task verify <task> --manual AC-NN --refresh --reason "…"` renews manual evidence for
  the current commit without a new file, recording the reason and the previous commit.
- `swfactory task verify --manual` takes `--by person|agent` (default `agent`), stored with the
  evidence. The `/factory-build` lead now asks you when a manual criterion needs your eyes.
- `swfactory task update <task>`: fetches and merges the base branch into the task branch (never a
  rebase). Conflicts are left in progress and listed; approvals and task state are not touched.
- `swfactory task show` reports `behind`, the base commits the task's branch lacks, and
  `task finish` warns when it is not 0. The lead agent updates the task before verifying and
  finishing.
- `swfactory task cleanup --ignore-hook-failure`: remove a workspace although the repository's
  archive hook failed; it is reported as a warning and as `archive_hook_failed: true`.
- `swfactory task publish --wait-ci <minutes>`: with `integrate = "merge"`, wait for the PR's
  pending checks before deciding whether to merge.
- `ci` (status and failing or pending check names) in `task show --json` for a published task and
  in `task publish --json`.
- A `[checks]` entry can name its folder: `lint = { command = "ruff check .", cwd = "apps/backend" }`.
  Plain command strings work as before, and their verification plan digest does not change.
- `swfactory doctor` (and so `init --plan`) warns about check commands that can never run without a
  shell; `swfactory report` counts them as `check_commands`.
- `[[environments]]` entries accept `deploy_command` (placeholders `{sha}` and `{ref}`):
  `/factory-deploy` hands it to you, filled in, instead of the `gh workflow run` flow and never
  runs it; `swfactory task check-deploy` reports it under `deploy_commands`; and `/factory-init`
  asks for it when the repository shows a deploy command (#36).
- `[verify] exclusive = true`: the verifies of different tasks run one at a time; a waiting one
  says which task it waits for and gives up after 60 minutes with `verify_busy`.
- `[verify] ready`: a command that `task verify` and `swfactory check` run first. If it fails they
  answer `environment_not_ready`, run no check and record nothing. `doctor` suggests it for a
  shared Compose datastore.
- Usage limits: a task whose lead or reviewer stopped at one shows as `blocked` (`usage_limit`) with
  the reset time, in `status`, `task show`, `task wait` and the board. **Breaking:** `task review`
  refuses a reviewer of a provider at 100 % (`agent_limited`).
- `swfactory task resume <task>` continues the stopped sessions after the reset; `--relaunch` closes
  them and launches a fresh lead on the account active in Orca. Nothing resumes on its own.
- The board shows each provider's usage, warns before starting a task near the limit and offers
  Resume and Relaunch.
- `swfactory init --trial` tries the setup hook and every check in a throwaway Orca workspace that
  holds the uncommitted changes, reports each one's status and duration, and removes it (#46).
- Re-running `/factory-init` adds to `.factory/config.toml` the keys it lacks, with their defaults
  and a comment, without changing existing values; `init --plan` lists them in `config`, and
  workarounds no longer needed (checks wrapped in `bash -c`/`sh -c`) in `obsolete`. Applying records
  `[init] swfactory_version` (#46).

### Changed
- `swfactory improve` reads transcripts as a stream (lower memory on large sessions) and skips a regex scan that matched nothing (about half of a Claude transcript parse); `init` and `doctor` make fewer `orca` and `gh` calls, and `init --apply` no longer re-runs doctor when `--exclude` names the ADR or agent settings.
- **Breaking:** compact `task review` no longer has `prompt` and `run`, and compact `task review-complete`
  no longer has `review.submitted_report`, `review.diagnosis` and `review.design_digest` (about 5 KB and
  1.2 KB less per call, repeated each review round); `--full` has them all. Compact `task show` of a
  claimed, unfinished task adds `behind`, so the lead no longer reads `task show --full` for it, and the
  `factory-build` skill reads `task show --full` once instead of twice.
- Faster: the commands start about 130 ms sooner (modules, `yaml` and the version are loaded when a
  command needs them), and writing a task's state no longer scans the whole text for every secret shape
  (a 64 KB text without a trigger word: 114 ms to under 1 ms). What is masked does not change.
- The board is lighter: its ETag ignores what the page never prints (checkpoint minutes, terminal activity), so an idle poll gets a 304 while an agent works; `/api/board` and `board snapshot` drop task fields the page never reads (about a third smaller); and a reviewer's transcript head is read once, not on every snapshot.
- Every command runs fewer `git` processes: the main checkout is looked up once, a commit compared with itself needs no call, `status` skips the remote probe while the fetch is throttled, and pushing approvals repeats no checks. Task, lock and planning files share one atomic write. Same output.
- **Breaking:** there is one review, of conformance and quality together, instead of `quality` and
  `conformance`. `task review` no longer takes `--type`, always launches an Orca agent with the
  reviewer model of its provider (the lead's provider when `agents.reviewer` is empty; the native
  subagent path and the `<agent>-subagent` labels are gone), and needs current manual evidence
  (refused with `manual_evidence_stale` up front; `task finish` says which evidence is stale).
  **A task in flight at the upgrade needs one new review:** runs and reports of the old types stay
  as history and do not count, and an unfinished one cannot deliver.
- **Breaking:** `[review] mode = "auto" | "always" | "never"` replaces `review.quality` and
  `review.conformance` (still read; `/factory-init` moves them). A design task's `review` is `true`
  or `false` (the old lists still mean `true` when not empty).
- **Breaking:** the review report has no `type` nor `deviations`; each finding has a `kind`
  (`quality`, `conformance`, `rule`), coverage is required with `status`, `evidence` and one `note`,
  a violated requirement fails the verdict, and `diagnosis` is optional free text.
- **Breaking:** `task review --full` only controls the output; `--whole` reviews the whole task diff.
- **Breaking:** `task review` on a task in progress hands over the person's notes (a pause note blocks
  it) and moves it to `in_review` by itself, and refuses with `verify_needed` unless the checks are
  proven for the current code. `task submit` is gone.
- **Breaking:** `task review-wait` is now `task wait` (see Added).
- **Breaking:** review runs no longer store the design (`design_text`): the approved design is kept
  once per version in a file, named by the run's new `design_snapshot`.
- The reviewer's prompt is a few kilobytes: the diff stat, the commits, the requirements with their
  evidence and the report schema, no run JSON (over 24 KB it is handed to the reviewer as a file, and
  `/factory-build` passes it unchanged). A re-review after a small fix looks only at the new
  change (same design and base) by default, with no line limit, three times in a row (#45).
- Reviewers check the change against the repository's rules (`AGENTS.md`, `docs/conventions.md`)
  and against persisted data, stored configuration and deployed contracts; the designer and the
  design critic ask about them too.
- **Breaking:** `task verify` runs only what is not already proven for the code as it is and reuses
  the rest; `--force` runs everything again. `--failed` (now the default) and `--plan` are removed.
- **Breaking:** `task verify` answers in one line, and with `--json` returns `status`, `ran`,
  `reused`, `failed`, `acceptance` and `seconds` (`--full` keeps the previous data too). The end of a
  failing command's output goes to stderr.
- The lead verifies once when the work is done and again after a fix, and no longer runs the whole
  suite itself or follows the `nohup` and polling recipe.
- **Breaking:** models are set per provider and role in `[models.<provider>]` (`lead`, `reviewer`,
  `advisor`, `worker`, each with `_effort`). `task launch` and `task review` no longer take `--model`,
  `--effort`, `--reviewer-model` or `--reviewer-effort`, `idea design` no longer takes `--model` or
  `--effort`, and the board asks only which provider implements and which reviews. The old
  `agents.*_model` / `*_effort` keys are still read; `/factory-init` moves them and `doctor` warns.
  `/factory-init` asks the providers and the model of each role.
- **Breaking:** every command prints compact output by default, in `--json` and in plain text; the
  new global `--full` returns everything. `task show`, `status`, `task list`, `doctor`, `init --plan`,
  `design show/register` and `check` have their own compact shape; elsewhere several records are
  shown as `{count, latest}` and long texts are cut. Errors have a `next` line and at most five
  details. Run `/factory-init` in each repository to update the skills that need `--full`.
- **Breaking:** `task show` and `task list` no longer look for merges, deploys, usage limits or CI
  (only `task show --full`, `status` and `sync` do), and `status` looks for them at most once a
  minute.
- **Breaking:** the proof plan is gone (`task proof-plan`, its fields in `status`, and the gates in
  `finish` and conformance), and so is importing a report with `task review --record`. Records that
  hold a plan still load.
- **Breaking:** `[language] artifacts` now sets the language of what agents write (it was always
  English): `task show --json` has `language`, and the skills and the `AGENTS.md` section follow it.
  An empty or non-text value is now refused. Run `/factory-init` in each repository to update (#34).
- **Breaking:** a check or acceptance command that starts with `cd` or has an unquoted shell operator
  as a word of its own is no longer run (it failed in confusing ways): it is `not_run`, and says what
  to do.
- **Breaking:** `swfactory task publish` never merges a PR whose CI failed, is still running or
  cannot be read: the task stays `to_merge` and a warning says why. `factory-build` publishes with
  `--wait-ci 30`.
- `/factory-improve` investigates the whole adoption: a swarm of subagents (`models.worker`), one per area (main-checkout sessions, task sessions by role, errors and verifies, installed skills against repo rules, git history and CI, `.factory` state), scoped by period or tasks, with no cap on transcripts. It ends in one merged list of swfactory issues and repo fixes.
- More answers say what to do next: `task review` and a pending `task wait` give the `task wait` command, `publish` gives why a PR was not merged and how to continue, and `environment_locked` / `environment_not_ready` errors carry a `next`.
- Skills are shorter: each keeps the normal path and reads rare cases (resume, environments, manual
  criteria, stuck reviews, publish problems, deploy workflow) from references only when they happen.
  A lead loads about 7 KB on a normal task instead of 20 KB.
- `swfactory check` reports each check's `seconds` and keeps the `log` of one that did not pass.
- `/factory-init` investigates the repository with subagents (`factory-swarm`, on the lighter
  `worker` model; its workers can be asked for facts with evidence and may run commands only in a
  throwaway workspace), always asks every decision with the evidence, a recommendation, alternatives
  and what it changes (language, checks, CI, isolation, integration, conventions, agents, reviews,
  environments, approvals, sensitive data, decision records), and tries the setup and the checks with
  `swfactory init --trial` after applying. `swfactory install-skill` also installs `factory-swarm`, so
  it can investigate a repo that has no Factory yet (#46).
- `doctor` and `init --plan` no longer warn about a shared Compose datastore when the repository's
  `orca.yaml` has a `scripts.setup` hook, and `/factory-build` leads start shared services only from
  the main checkout, never from a task worktree.
- `/factory-help` lists every shipped skill and the current `max_failed_rounds` name, and every wait
  in the `/factory-build` lead's instructions now has a limit and a next step (re-run `/factory-init`
  to update installed skills).
- Agents write decision records where the repository keeps them: `task show --json` has `adr`
  (`dir`, `filename_regex`, `superseded_marker`), `/factory-build` follows the existing records, and
  with `[docs.adr].dir` elsewhere `/factory-init` plans no `docs/decisions/index.md` and protects
  that folder from deletion instead (#32).
- The board is faster and lighter: it answers with what it last read and reads again behind that,
  reuses each task's row while nothing about it changes, and the page redraws only when something it
  shows does. It refreshes every 3 s while an agent works or a review runs and every 15 s otherwise.
- The skills are tighter: the lead reads `task show --full` once and works from the open findings
  of `task wait`; `task launch` without `--agent` reuses the last agent; the design self-review and
  the init trial loop are bounded; reference files carry no `factory-template` mark of their own
  (the skill's covers them); the `AGENTS.md` template lists all ten skills; the reviewer says so when
  its brief gives no evidence.
- Docs: the 3.4 to 3.5 upgrade guide lists the new refusals and their flags; exit codes, `task todo`,
  `idea drop`, `board --port` and the flag position are documented.
- `task finish`, `task review`, `status` and `task list` run fewer git commands (finish 30 → 22, review 18 → 14, status 22 → 15 on a small repository), and task commands no longer re-read each change to sync it.

### Fixed
- On Windows, the error for a missing `orca` says where Orca's installer usually leaves it (#27).
- A design with `- AC-01:` and no text, or `- AC-01 : text`, was approved and then refused by `task review`; the design check now refuses the empty one and both read the same lines. A repeated key in a task's `acceptance` is refused instead of keeping the last, and `\"` inside a double-quoted AC command no longer reads as a pipe.
- `/factory-init` left a top-level `review.quality = …` in place and added `review.mode = "auto"` over it; it now moves it, and `doctor` warns about the old keys. It no longer escapes non-ASCII text in `.claude/settings.json`, and `--apply` warns about what is left, not what it just fixed. The seeded default is `review.max_failed_rounds` (`max_rounds` still works).
- `improve extract` kept no cost for a session whose continuation had none (it reported `0`), counted resumed sessions twice in the `repo` block, left Codex subagents with the `descendant` attribution, and read transcripts older than `--since`.
- `memory check` reported valid links such as `/docs/b.md`, `b.md?plain=1` and `HTTP://…` as missing.
- A `deploy_check` with `&&`, `|` or `>` ran its first command with the rest as arguments; it is now a gap, like a check.
- Masking caught too little: passwords in URLs (`https://user:pass@host`), `Bearer`/`Basic` credentials, JWTs, quoted and JSON values (`"password": "two words"`), `--password x`, `aws_secret_access_key`, `private_key`, `credentials`, and GitLab, Google, Stripe and `ASIA` keys now go out as `[redacted]`, and masked JSON stays valid. Error messages are masked when printed, text evidence of `task verify --manual` is stored masked (a link is resolved before the secret-file check), and the log of a check is masked as a whole even when the run is interrupted; only the tail of a check's output is kept in memory.
- The board answers a non-ASCII token with `403` instead of dropping the connection, closes idle connections after 30 s, sends `X-Frame-Options: DENY`, `frame-ancestors 'none'` and `nosniff`, and a refresh that dies no longer blocks the board.
- File names with accents or other non-ASCII characters now come back from git as they are (they were
  C-quoted, so committing the workspace or checking the scope failed on them).
- Network git and `gh` commands never wait for a credential prompt or for input, and give up after
  two minutes (`git_timeout` / `gh_timeout`, with a `next`) instead of hanging `task update`,
  `publish`, `finish` and the board.
- An interrupted `task claim` (Ctrl-C, SIGTERM) no longer leaves a claim without a task.
- `init` sets Orca's base ref to `origin/main` or `origin/master` when `origin/HEAD` is unset, not to
  the branch that happens to be checked out.
- `task publish` without an `origin` remote says `no_remote` with what to do, a `gh pr create` that
  prints no URL is `gh_failed`, and two publishes of one task no longer run at the same time
  (`publish_running`).
- `task update` waits for no running verify (`verify_running`) and warns when it moves the branch of an
  `in_review` or `to_merge` task, whose checks and reviews ran on the previous commit.
- An `orca` call whose arguments are too long is `orca_failed`; a config that is not UTF-8 text is
  `config_invalid` (a UTF-8 BOM is accepted); Ctrl-C exits 130 and a closed pipe (`| head`) ends quietly;
  a half-written last line in a task's events no longer corrupts the next event.
- `board stop` no longer fails with `IncompleteRead` when the board closes while answering its health check.
- Relative times on the board ("5m ago") stayed as they were until something else changed.
- A design open on the board could stay on "Loading the design…" after the board refreshed.
- A configured lead model was ignored when `agents.lead` was empty or another agent was chosen, so the
  lead ran on the agent's own default model. Each provider now has its own models.
- A task merged without a pull request to ask now records as `merged_at` the time of the merge, not
  the time swfactory noticed it, and `task merged` takes it from the pull request or git. Running
  `task merged` on a `done` task succeeds with `already: true` (#75).
- Two `task verify` runs of the same task can no longer overlap: the second one is refused with
  `verify_running`.
- An approval message may write the change id loosely (`CHG 1`, `CHG1`, `CHG_1`, `CHG-01`); a task
  id such as `CHG-1.1` no longer counts as naming `CHG-1`.
- `design approve` run in a task worktree now says that the person approves from the main checkout,
  and names its path, instead of suggesting `git switch`.
- Security: reading a Codex session no longer hangs on a command string with many backslashes and
  no closing quote (regular expression denial of service in telemetry, CodeQL alert #2).
- After `swfactory task rework`, reviews keep the agents chosen before: the new attempt copies them
  until a new `task launch` chooses again.
- `swfactory task review --agent` refuses an unknown agent before reserving anything
  (`review_agent_unknown`).
- A task that merged a newer `origin/<base>` while the local base branch was behind no longer
  counts other tasks' work as its own in commits, scope and category checks, or reviews (#41).
- `task cleanup`, including the automatic one after a merge, now runs the repository's `orca.yaml`
  archive hooks, so per-task resources are no longer left behind. A failing hook keeps the workspace
  (`archive_hook_failed`).
- The board no longer logs a traceback when the browser closes a connection while it is answering.
- A task claimed outside the board (`swfactory task claim`, `/factory-build`) now comes off the
  to-do list in `planning.json`, as one started from the board does.
- Claude sessions of Orca-managed accounts (and of `$CLAUDE_CONFIG_DIR`) are found: the board's
  subagents and `/factory-improve` no longer miss them.
- `/factory-quick` with a merge waits for the PR's checks (`gh pr checks --watch`, bounded), stops
  if one fails and uses the repository's merge method, instead of a fixed `--merge` without looking
  at CI.
- Usage errors carry a `next` (`swfactory <command> --help`), and `task review --agent` offers the
  same choices as `task launch`.

## [3.4.0] - 2026-12-08

### Added
- `swfactory report [--json]`: an environment report to paste into a bug report — swfactory,
  Python and OS versions, git/gh/uv, Orca (installed, version, running, local), the agents found,
  the repository's Factory state (task counts, config key names, template drift) and doctor's
  problem and warning counts. It never includes config values, task content, remote URLs or the
  repository name; home and repository paths are replaced, secrets are masked, and a `redacted`
  section counts what was replaced. It exits 0 even when Orca or an agent is missing.
- Issue forms (bug, tested on, feature), a pull request template, `CONTRIBUTING.md` (including
  contributing a skill without Python and AI-assisted contributions), `SECURITY.md`,
  `CODE_OF_CONDUCT.md` (Contributor Covenant 3.0) and `ROADMAP.md`.

## [3.3.0] - 2026-12-07

Run `/factory-init` in each repository after upgrading to install the new `/factory-swarm` and
`/factory-deploy` skills and the updated `/factory-board`, `/factory-build` and `/factory-status`.

### Added
- A redesigned board in two tabs. **Planning** lists ideas and every change as a feature, grouped,
  with its phase, the goal of its design, a design reader, its tasks (proposed until approved) and
  who builds each; designs are approved and tasks sent to To do from there. **Development** is a
  kanban of To do, In progress, In review (ready to merge first, then reviewing) and Done, with a
  *Needs you* strip, agent logos, each task's last step, criteria and PR. Light and dark.
- `swfactory task rework <task> --feedback "<text>"`: request changes on a finished (`to_merge`)
  task. It returns to `in_progress` with a new attempt; a new lead continues in the same workspace,
  branch and PR. Task state gains a `rework` list (older records lack it). The board's **Request
  changes** runs it and launches the lead with the previous agent.
- `swfactory idea list|add|drop|design`: loose ideas to design later; `design` starts
  `/factory-design` with an agent in the main checkout's Orca workspace. `swfactory design register
  --slug <slug> --idea I-N` reserves the change for that idea and retires it from the ideas.
- `swfactory init` also plans and updates the Factory skills of live task workspaces (`workspaces`,
  id `workspace:<task>`): it writes the current templates there and commits only those files on
  the task's branch, so a lead relaunched there (requested changes, recovery) finds
  `/factory-build`. The Factory's own installed files (`.claude/skills/factory-*`,
  `.agents/skills/factory-*`, `.codex/rules/factory.rules`) no longer count as behavioral changes,
  so they never make a review stale.
- `swfactory design group <change> <name>|--clear` and `swfactory task todo <task> [--remove]`: the
  board's groups and To do list, kept locally in `.factory/state/planning.json` (`schema_version` 1).
- `[[environments]]` in `.factory/config.toml`: a repository declares its own named environments
  (0..N, any shape — a laptop's `local`, a shared `staging`, `production`, or none at all), each
  with an optional `deploy_check` command whose JSON output is recorded as an observed fact per
  task and environment under `.factory/state/<task>.json`'s new `deploy` field — swfactory never
  runs anything else against a declared environment unless it is explicitly confirmed
  `isolated_from_production` (or `agent_may_act_freely` is set outright): a `tier` of
  `development` is only ever a suggested default, never inferred as safe to act on by itself.
- `[approvals.categories.<name>]`: a repository declares change categories (by path glob and,
  optionally, content pattern) that always need an explicit extra approval at `task finish`,
  independent of and in addition to the task's design approval. `swfactory task approve-category
  <task> <category> --note "<text>"` records it; an unapproved match blocks `finish` with
  `gates_not_met`, naming the category.
- `swfactory task check-deploy <task>`: re-runs a merged task's configured `deploy_check`(s) on
  demand and reports the result.
- `[docs.adr]`: a repository's own ADR directory, filename pattern and superseded-status marker,
  read by `memory check` instead of the hardcoded `docs/decisions/` default. `/factory-init`
  detects an existing one-file-per-decision structure living elsewhere and proposes recording it,
  rather than assuming every repository's decisions live where swfactory's own do.
- `/factory-swarm`: a shared skill for fanning a research or review question out to several
  parallel subagents — only for genuinely independent sub-questions, never for splitting
  implementation work — with guidance on writing self-contained briefs and synthesizing
  conflicting reports. `/factory-design`, `/factory-improve` and a build's review step reference
  it instead of reimplementing fan-out guidance each.
- `/factory-deploy`: checks whether merged work is ready to deploy to one of a repository's
  declared environments (merged, CI green for that exact commit, its tasks done, what's shipping
  since the last recorded deploy) and, only when GitHub's own environment protection guarantees a
  human other than the trigger must approve the run, queues that deploy workflow for review —
  otherwise it hands over the exact command. It never approves a pending review, bypasses a
  protection rule, reads an environment's secrets, or runs anything against production.
- `swfactory env lock|unlock|heartbeat|status <environment> --task <task>`: an exclusive,
  TTL-based lock per declared environment (`.factory/state/locks/`), for a shared, non-ephemeral
  environment several concurrent tasks could otherwise collide on. A stale lock (no heartbeat
  within its TTL) is taken over automatically.
- The board can now, in addition to looking: approve a design that's `awaiting_approval` (one
  click, a second confirms; rejecting stays chat-only), launch a `ready` task with a chosen
  agent/model/effort, approve a pending sensitive category on a task (with a required note), and
  open a task's PR as a direct link — each going through the exact same `tasks.py`/`design.py`
  functions the CLI already uses. A separate per-render action token (never the CLI's own stop
  token) authenticates these from the page; `approval.json`'s `method` field may now be `"board"`.
- The lead's build guide documents running a long check (typically the test suite) detached with a
  completion sentinel and backoff polling, instead of blocking and repeatedly paying for Codex's
  own full-history-resending background-poll mechanism.
- `design.md`'s template gained an optional "Backward compatibility and rollback" section, for a
  change touching a live system's data, schema or already-deployed clients.
- `AGENTS.md`'s template adds a critical rule: on conflict with the code, the code wins (fix the
  doc in the same change, don't bend working code to match a stale rule). `architecture.md`'s
  template gained an optional "Key invariants" section for rules not visible from a single file.
  The ADR template adds a `proposed` status and states that an `accepted` one is binding: a
  conflicting task stops and proposes changing the task or the decision, never silently overrides
  or outgrows it.
- `swfactory doctor` warns, as a loose signal only, when a Compose file looks like it runs a
  long-lived datastore and nothing in the usual dependency manifests suggests tests provision
  their own isolated instance — pointing at `/factory-design` to look at decoupling them, the
  same hand-off `/factory-init` already uses for a tracker's pending work. It never claims the
  checks actually depend on that service, and it never proposes or writes a fix itself.

### Changed
- Skill triggers and examples show English first, with the Spanish phrase right after; every
  Spanish trigger still works. `/factory-help` says once that the agents understand English and
  Spanish while everything written to the repository stays in English.
- The user guide is split into short pages under `docs/guide/` (`docs/guide.md` is now their
  index), with contributor-facing contracts under `docs/internals/`. A new `docs/comparison.md`
  maps swfactory against other agent workflow tools.
- The package is classified as Beta.
- The board keeps one width in both tabs, lists groups alphabetically and features in lifecycle
  order (awaiting approval, in design, approved, in development, done), titles a change reserved
  from an idea with the idea's text until its design has a title, follows edits to the URL hash
  on a loaded page, and shows project-check criteria as "Check: test". A snapshot embeds each
  change's masked design, so its design reader works without a running board.
- A shorter README; the FAQ moves to `docs/faq.md`.

## [3.2.0] - 2026-11-03

Run `/factory-init` in each repository after upgrading to install the updated skills and roles.
Existing bare conformance passes remain in history but need a new covered review before closing.

### Fixed
- The board honors an authenticated stop even if the client disconnects while its response is
  being sent. The CLI reads that response completely before closing the connection.

### Changed
- New managed conformance reviews require a proof plan and complete requirement coverage against
  their reserved design, verification definitions and evidence. Bare legacy conformance passes
  remain readable but must be replaced to satisfy closing gates.
- Review limits count applicable failures per type since the last authorized continuation;
  passes, historical results and duplicate deliveries do not spend the allowance. Findings keep
  stable ids, explicit resolutions and evidence-backed diagnoses. `review.max_failed_rounds`
  replaces `max_rounds` (accepted as a fallback alias with the new semantics).
- Project memory is prepared before final reviews. A shared configurable memory path policy
  handles package documentation, executable documentation and review/check freshness separately.
- Prompt-level mitigation: lead, planner and reviewer templates ask agents
  to consider related cases when correcting a defect. This is guidance, not a code-enforced
  guarantee of correction completeness.

### Added
- `swfactory task proof-plan <task> --file <plan.json> [--evidence <text-file>]` records scenarios,
  assertions and distinguishing tests using existing verification executions. Optional change-wide
  `C-NN` obligations belong in the approved design's `## Constraints` section.
- Review diagnosis and finding status in task views; the board shows the failure explanation.
- Explicit shared check/task-verification references for acceptance criteria, inspectable
  execution plans and one evidence file per execution. Changed definitions invalidate old
  evidence. Legacy commands stay independent and repeated verify calls always run afresh.
- Session registration for external validations and provenance-aware metrics: raw/unique calls,
  inherited-record deduplication, explicit unknown outcomes, per-session usage coverage,
  conservative parent/child aggregation, read-only SQLite fallback and unblock counts.
- Durable review requests with pinned commits/designs, direct idempotent reviewer delivery,
  bounded waits and explicit cancellation. Quality precedes conformance. Task views and finish
  share review freshness checks; late results remain in history.

## [3.1.0] - 2026-10-29

### Fixed
- `swfactory improve extract`: a Claude session/subagent file with no `cost-state` entry is no
  longer silently excluded from the Claude cost total just because another file for the same task
  had one — its usage is now reported separately under `tokens.usage_only_tokens`, with
  `tokens.files_with_cost_state` / `tokens.files_usage_only` counts and a coverage gap naming the
  split. A Codex tool call whose arguments aren't a recognized `command` shape (including the
  `tools.exec_command({cmd: ...})` script-call form some `codex-cli` versions emit) is no longer
  dropped from the count with an implied "no failures" — it's now parsed when recognized, and
  otherwise counted under a new `unsupported_calls` field with a coverage gap, instead of being
  silently absent from `repeated_failing_commands`.

## [3.0.0] - 2026-10-28

Run `/factory-init` in each repository after upgrading: it installs the new `/factory-improve`
skill.

### Added
- `swfactory improve extract --tasks CHG-N.M,...` and `swfactory improve audit`: read-only,
  `--json` commands that gather deterministic evidence (tool calls, repeated/failing commands,
  token totals, review rounds, recoveries, subagent counts) from a task's state and its Claude
  Code / Codex session transcripts, and structural checks over swfactory's own shipped skills
  (size, duplicated instructions, references loaded unconditionally).
- `/factory-improve`: a skill that uses both commands, plus its own grounding and judgment, to
  propose evidence-cited ways to reduce rework and quota spend in swfactory itself, writing a
  `design_<slug>.md` only after the person confirms each one.

## [2.1.0] - 2026-10-26

Run `/factory-init` in each repository after upgrading: it updates the skills and the
`## Software Factory` section of `AGENTS.md`.

### Fixed

- A reviewer's `verdict` is honored: a `fail` is recorded even without blocker or major findings
  (with a warning to ask the reviewer what must change), and a `pass` with `blocker` or `major`
  findings is recorded as `fail`, with a warning. `verdict` (`pass` or `fail`)
  is now required in the reviewer JSON.
- `task finish` refuses a workspace with uncommitted changes to tracked files, checks that ran
  while there were any, and a criterion or check whose evidence file is missing. Untracked files
  (not ignored; `.factory/` and `.claude/settings.local.json` aside) are a warning at `verify` and
  `finish`: they are not part of the branch.
- Evidence is no longer overwritten: each `task verify` (and each manual evidence) is saved in its
  own folder, `evidence/<task>/<UTC time>/`, so earlier events keep pointing to their own output.
- Without Orca's model catalog, a Claude model said as a family and a version is completed to
  Claude's id scheme ("opus 5.5", "opus-5.5" and "claude-opus-5.5" are `claude-opus-5-5`) instead
  of being passed as written, which the agent refused; Claude Code's aliases are lowercased
  (`Opus` is `opus`, `Sonnet [1m]` is `sonnet[1m]`). For Codex, a GPT model is completed to
  OpenAI's lowercase ids ("GPT 6.1 Sol", "gpt6.1-sol" are `gpt-6.1-sol`). Other names are still
  passed as written.
- `/factory-init` updates the `## Software Factory` section of `AGENTS.md` when the person has not
  edited it (its hash is recorded in `[templates]`, and the sections earlier versions installed are
  recognized); an edited section is shown as a diff, never overwritten.

### Added
- `swfactory design register` refuses AC commands that need a shell (pipes, `&&`, `;`,
  redirections, globs, `$VAR` outside quotes) and, like `design approve`, warns when an AC
  command's program is not found (a sentence written where a command goes). The design critic
  checks every AC command as the verifier will run it, or asks for `manual`.
- `swfactory doctor` (and the `init` plan) warn about instructions and docs that still name an old
  skill or command (`/factory-implement`, the `factory` command); `/factory-init` fixes them.
- `task verify` records `dirty` in the checks and warns about uncommitted changes and untracked
  files.

## [2.0.0] - 2026-10-20

A major version: `/factory-implement` is renamed `/factory-build` and `done` now means merged.
Upgrade notes are in the user guide (section 14, *Upgrading*).

### Added
- `swfactory sync`: fetches `origin`, fast-forwards the base branch when the main checkout is on
  it, rebases and pushes local approval commits. It never merges, forces or touches uncommitted
  work; what it cannot do is a warning.

- A new task state, `to_merge`: `task finish` moves a task there, and it becomes `done` once its
  work is merged into the base branch. A pull request merged on GitHub counts, also squashed or
  rebased (`gh pr view`); without one, the branch's commits must be in the base. A pull request
  closed without merging needs the person. `swfactory task merged <task>` records a merge the
  Factory cannot see. The board has a *To merge* column and records merges once a minute.
- Each task chooses how it integrates: `integrate: pr` (the person merges the PR) or
  `integrate: merge` (`task publish` opens the PR and merges it right away with a merge commit).
  The default is `git.integrate` (`pr`); the designer asks in the outline.
- The task branch is pushed when the task is claimed (visible on GitHub from the start) and again
  when it is finished. The PR is linked to the Orca card.
- After a merge the remote branch is deleted, and `git.cleanup` (`ask`, `always`, `never`) decides
  whether the workspace and the local branch are removed. `swfactory task cleanup <task>` removes
  them (never with uncommitted files), `--keep` keeps them.

- `swfactory task recover` also hands a `blocked` task (not `design_changed`) to another agent;
  `--replace` confirms that a session whose terminal is still open is abandoned.
- `swfactory design register` warns about independent tasks whose `scope` overlaps.

- Models for the lead and the conformance reviewer, named as the person says them ("opus 5.5"):
  `task launch --model/--effort/--reviewer-model/--reviewer-effort`, resolved with Orca's model
  catalog (`swfactory models`), recorded in the attempt and used for the conformance review.
  `[agents]` in the config sets the default agents, models and efforts.

- `/factory-init` proposes migrating what another workflow left: instruction files, skills,
  agents and commands of other setups, and task or progress trackers (`migrate` in the plan).
  A folder of another workflow can be deleted whole, with backup.
- `/factory-init` creates a root `README.md` when there is none.

- `/factory-quick`: a small change without design or workspace, with the project checks
  (`swfactory check`, which records nothing), a commit and a push with a PR or a merge.
- `/factory-help`: how the Factory works and the next step in this repository.
- `/factory-build` launches several tasks at once: a list of ids, a change (its ready tasks) or
  every ready task, after one confirmation.
- The user guide has an *Upgrading* section, with the notes for moving from 1.x.

### Changed
- `/factory-implement` is now `/factory-build`. `/factory-init` installs it and removes the old
  skill's files; until then, leads are launched with the old skill's name.
- The index of `docs/` is `docs/index.md`, and the decisions index `docs/decisions/index.md` (a
  README is for people). `/factory-init` renames an existing `docs/decisions/README.md` and fixes
  the links to it in `AGENTS.md` and `docs/`.
- The board is simpler: a logo, no *Activity* feed, and shorter cards (the next step moved to the
  card's details; checks show only when they fail; one line for the running subagents). The backlog
  shows ready tasks first, *Done* the tasks merged most recently first, and the other columns the
  most recently updated first.
- Shorter, more descriptive ids: changes are `CHG-12` (in a `CHG-12-<slug>` folder, from
  `design register --slug`), tasks `CHG-12.1`, and every command takes them typed short (`12`,
  `12.1`). Orca workspaces and branches are named after the task and its title
  (`chg-12.1-recurrence-model`) and the card shows `12.1 · <title>`. Ids of earlier versions
  (`CHG-0012`, `CHG-0012-01`) keep working, and numbering goes on after them.
- The designer and the design critic make every real dependency explicit in `depends_on`, and the
  lead blocks a task with `missing dependency: …` when the design missed one.
- A command refused because the task is blocked says how to unblock it.
- `done` now means merged: dependencies only wait for their tasks to be `done`, without git checks.
  Tasks finished with an earlier version are checked once and go back to `to_merge` if they are
  not merged.
- Claiming a task and approving or rejecting a design fetch `origin` first; `swfactory status`
  fetches at most once a minute. Merges done on GitHub are seen without pulling by hand.
- Task workspaces start from `origin/<base>` when the approval is there (the local base otherwise).
- Approving or rejecting pushes the base branch when the approval is all it would publish; the
  person's own unpushed commits are never pushed (a warning says so).

## [1.1.0] - 2026-10-18

### Added
- Windows support. The CI runs every test on Linux, macOS and Windows with Python 3.11-3.13.
- `SWFACTORY_ORCA` and `SWFACTORY_GH`: how to run Orca's or GitHub's CLI when it is not on `PATH`
  (a path, or a JSON list of a program and its arguments).

### Changed
- Task state locks work on every OS: writers take turns on a `.<task>.mutex` file next to the
  state, with `fcntl` on Linux and macOS and `msvcrt` on Windows.
- The board no longer inspects process ids: `swfactory board stop` asks the board to stop over
  HTTP with a token only its owner can read, and the board recognizes the server it launched.
- Repository files written by `/factory-init` and approvals always use LF line endings; paths
  recorded in state and plans always use `/`.
- Output of `git`, `orca`, `gh` and the check commands is read as UTF-8, and the CLI writes UTF-8.

### Fixed
- The board's `board.json` could be read half-written while the board started (an intermittent
  test failure); it is now written atomically.
- On Windows, a check command's backslashes are no longer eaten, and `orca.cmd` shims never get
  text that `cmd.exe` would reinterpret.

## [1.0.0] - 2026-10-18

First stable release, published as `swfactory` on PyPI.

### Added
- Five skills for Claude Code and Codex: `/factory-init`, `/factory-design`, `/factory-implement`,
  `/factory-status` and `/factory-board`.
- The `swfactory` CLI: designs with explicit approval, tasks in
  their own Orca workspace, verification with evidence, quality and conformance reviews, closing
  gates, publishing the task branch and PR, notes, pauses, interruption and recovery, project
  memory checks.
- `swfactory board`: a live, read-only kanban of the tasks in an Orca tab or any browser, with the
  agents, terminals and subagents running in each task.
- `/factory-init` installs a prompt rule for Codex (`.codex/rules/factory.rules`) so approving or
  rejecting a design asks the person, as Claude Code's `permissions.ask` does.
- A user guide (`docs/guide.md`).

### Changed
- The package, the module and the command are now `swfactory` (formerly `factory`).
- A lead agent that dies while its task is in review is now detected as interrupted, and recovery
  keeps the reviews already recorded.

### Verified
- End to end on Linux with Claude Code and Orca 1.4.229. The test suite passes on Linux and macOS
  with Python 3.11-3.13. Not yet verified on a real machine: Codex, and macOS with Orca. Windows
  is not supported.

## [0.1.0] - 2026-10-18

Initial development version (not published to a package registry).

[Unreleased]: https://github.com/MarianodelRio/swfactory/compare/v4.5.0...HEAD
[4.5.0]: https://github.com/MarianodelRio/swfactory/compare/v4.4.1...v4.5.0
[4.4.1]: https://github.com/MarianodelRio/swfactory/compare/v4.4.0...v4.4.1
[4.4.0]: https://github.com/MarianodelRio/swfactory/compare/v4.3.1...v4.4.0
[4.3.1]: https://github.com/MarianodelRio/swfactory/compare/v4.3.0...v4.3.1
[4.3.0]: https://github.com/MarianodelRio/swfactory/compare/v4.2.0...v4.3.0
[4.2.0]: https://github.com/MarianodelRio/swfactory/compare/v4.1.0...v4.2.0
[4.1.0]: https://github.com/MarianodelRio/swfactory/compare/v4.0.0...v4.1.0
[4.0.0]: https://github.com/MarianodelRio/swfactory/compare/v3.5.0...v4.0.0
[3.5.0]: https://github.com/MarianodelRio/swfactory/compare/v3.4.0...v3.5.0
[3.4.0]: https://github.com/MarianodelRio/swfactory/compare/v3.3.0...v3.4.0
[3.3.0]: https://github.com/MarianodelRio/swfactory/compare/v3.2.0...v3.3.0
[3.2.0]: https://github.com/MarianodelRio/swfactory/compare/v3.1.0...v3.2.0
[3.1.0]: https://github.com/MarianodelRio/swfactory/compare/v3.0.0...v3.1.0
[3.0.0]: https://github.com/MarianodelRio/swfactory/compare/v2.1.0...v3.0.0
[2.1.0]: https://github.com/MarianodelRio/swfactory/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/MarianodelRio/swfactory/compare/v1.1.0...v2.0.0
[1.1.0]: https://github.com/MarianodelRio/swfactory/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/MarianodelRio/swfactory/compare/v0.1.0...v1.0.0
[0.1.0]: https://github.com/MarianodelRio/swfactory/releases/tag/v0.1.0
