# Decisions to ask

These fourteen are the floor, not the ceiling: ask all of them, every time, in this order, a few
related ones per message, and then whatever else this repository needs (see the end). Each block: what was
found (with `path:line` or the command), your recommendation and why, the alternatives, and what
the answer changes. With no evidence, say so and still recommend. On a re-run, show the current
value and keep it unless there is a reason to change it. Keys are of `.factory/config.toml`.

Contents: 1 Language · 2 Checks · 3 What CI proves · 4 Environment and worktree isolation · 5 Integration · 6 PR title and commit conventions · 7 Providers and models · 8 Where agents open · 9 Review modes · 10 Deploy environments · 11 Approval categories · 12 Sensitive data · 13 Decision records · 14 Quieter, cheaper agent sessions · Beyond the list.

## 1. Language

- Evidence: the language of recent commits, PRs and docs, and the language the person writes in.
- Recommend: for `[language] artifacts`, the one the team already writes, offering the languages
  from the plan's `languages` list (`code`, `name`, `native`) and writing the chosen code (e.g.
  `es`); for `[language] person`, default to that same artifacts language, or ask if the person
  speaks a different language to agents (for example, English artifacts with Spanish replies).
- Alternatives: another catalog language, or a language outside the catalog only if the person
  asks for it.
- Changes: `[language] artifacts`, `[language] person` (every launched agent writes to the person
  in this language and in plain functional words), and the language named in `AGENTS.md`.
  `artifacts` sets both what agents write in the repository and the board's language; a language
  outside the catalog is still allowed for what agents write, and the board then shows its default
  language, English.

## 2. Checks

One answer per check (test, lint, typecheck, build, and per package in a monorepo).

- Evidence: the command, what it really runs, its folder, how long it takes.
- Recommend: an existing target or script that passes in a fresh worktree. Always propose test,
  lint, typecheck and build, or say why one is missing; never leave `[checks]` empty (without a check
  no task can be finished). When `doctor`'s `ci_parallel_tests` is `true` (CI runs `pytest -n` or
  `pytest --shard` while the local test command does not), recommend adopting the parallel test
  runner locally first — speeding up each run helps more than running multiple verifies at once.
- Alternatives: another command, a new Makefile target or script, none for that kind.
- Quieter output (`doctor --full`'s `quiet_checks`): offer each command's quiet variant next to it,
  as shorter evidence with the same result; never rewrite a command without the person's OK.
- Changes: `[checks]`, written `test = "make test"` or
  `lint = { command = "ruff check .", cwd = "apps/backend", timeout_minutes = 10 }`. No shell: no
  `cd …`, `&&`, pipes or redirections; several steps go in a target or script.

## 3. What CI proves

- Evidence: the jobs that run on pull requests, their duration, path filters and required checks.
- Recommend: leave to CI only what its CI runs on every pull request and is slow or needs a
  service. Without CI on pull requests, never `ci = true`. swfactory never merges a pull request whose
  CI failed, is still running or cannot be read, so what counts is that CI runs the check on every pull
  request; a required check also protects merges made by hand on GitHub: recommend it, do not demand
  it. When CI runs the check on every pull request and the repository has a faster affected-tests
  command, offer `quick` alongside `ci = true` so local `verify` runs the related tests and CI proves
  the full suite (commands receive `SWFACTORY_BASE` and `SWFACTORY_CHANGED`, a file with one changed
  path per line). Then also offer `[verify] after_update = "ci"` (default `"local"`): after an
  unrelated base update (`kind = "code"`), passed `ci = true` checks stay valid so the PR's CI
  confirms them instead of re-running locally, which saves a full local run each time the base
  moves. Never offer `quick` or `after_update = "ci"` when CI does not run that check on pull requests.
- Alternatives: run everything locally; `ci_checks = "local"`; `ci = true` without `quick`;
  `after_update = "local"`.
- Changes: `ci = true` and optional `quick` on the check, `[verify] ci_checks` (`defer`, the default,
  or `local`), and `[verify] after_update` (`local`, the default, or `ci`).

## 4. Environment and worktree isolation

- Evidence: services the tests need, Compose, `[workspace]` or `orca.yaml` hooks, fixed ports and
  shared services (with `path:line` and key names, never `.env` values), what a fresh worktree lacks
  (`doctor`'s `setup_hint`, if present, suggests the root lockfile's install command when
  `[workspace] setup` is unset), and `doctor`'s `machine` (`cores`, `available_memory_mb`). Note that swfactory exports
  `SWFACTORY_WORKSPACE_NUMBER`, `SWFACTORY_WORKSPACE_ID` and `SWFACTORY_PORT_BASE` (first of 10
  ports, `+0`..`+9`) to setup/archive hooks, `[verify] ready`, checks, acceptance commands and agents
  in every task workspace (never in the main checkout).
- Recommend: decide per resource as one decision with a recommendation:
  - **nothing**: when tests already isolate themselves (port 0, Testcontainers, in-memory or in-tree
    SQLite, mocks).
  - **isolate**: map the repo's variable names in `[workspace.env]` using `{number}`, `{id}`,
    `{port}`, `{port+1}`..`{port+9}` (plus optional `[workspace] port_base`), with a `[workspace]
    setup` hook to create the per-task resource and `archive` to drop it. If the repo code
    hardcodes a port or database name, propose a small repo change to read the env var with a
    default for the person to approve (see `references/isolation.md`).
  - **serialize**: when a resource cannot be parameterised (hard-coded callback port, licensed or
    external service, hardware). Use `[verify] exclusive` only for such a resource, and
    `[verify] max_parallel` for test collisions or CPU and memory contention (verify ignores `env lock`), and `[[environments]]` + `env lock` for an agent's
    manual use of a shared environment.
  Also recommend `[verify] ready` when a service must be up, propose `doctor`'s `setup_hint` as
  `[workspace] setup` when `[workspace] setup` is unset (never write it without the person's OK),
  and once `init --trial` runs, propose
  `[verify] max_parallel` from `max(1, min(cores // busy_cores_of_heaviest_check,
  available_memory_mb // peak_memory_mb))` (or `1` when `busy_cores` or `peak_memory_mb` is
  `null`); note that other load on the machine during the trial distorts those numbers.
  Also propose `[pilot] max_running` (tasks Autopilot runs at once) from `doctor`'s `machine` (`cores`
  and `available_memory_mb`): `max(1, min(4, cores // 4, available_memory_gb // 4))`, fallback `2`
  when unknown, and say why in one line.
- Alternatives: shared environment as it is, with its risk; isolate vs serialize; no hook; another
  `max_parallel`, `[pilot] max_running`, or `[workspace] port_base`.
- Changes: `[workspace.env]`, `[workspace] port_base`, `setup`, `archive` and `copy` (untracked
  files such as `.env`; `orca.yaml` scripts are used if unset), `[verify] ready` (a command written
  like a check, failing within 2 minutes when the service is down), `[verify] exclusive`,
  `[verify] max_parallel`, `[verify] timeout_minutes`, `[pilot] max_running`, and any approved repo
  change.

## 5. Integration

- Evidence: whether the base branch accepts direct commits (`AGENTS.md`, contributing guide, branch
  protection in `doctor`'s `github`), merge methods, required checks, who merges today. If the base
  branch requires pull requests, init lands on a branch and a pull request, `swfactory init --trial`
  runs there (it tests the worktree where it runs), and designs and tasks start once it is merged
  (they start from the base branch). Approving or rejecting a design commits to the local base
  branch directly and tries to push it; if a protected branch refuses the push, the commit stays
  local and `approve` warns that the base branch was not pushed.
- Recommend: `cleanup = true` (close idle agents after 10 minutes quiet and remove the merged
  workspace and local branch; leaving them open uses a lot of memory with many tasks). The mode
  (Copilot or Autopilot), not the config, decides who merges; swfactory merges with a merge commit,
  so that method must be allowed.
- Alternatives: `cleanup = false` (leave agents and workspaces open after merge; clean up by hand).
- Changes: `[git] cleanup`.
- Code scanning, only when `doctor`'s `git.code_scanning` is `true` (the repository uses it; `false` or
  `null` means do not ask and write nothing): what a pull request's new alerts (open on the PR, not on
  the base) do: `warn` (shown on the board, in `status` and in `task publish`; the merge goes on), `block`
  (swfactory's merge stops and says why) or `off`. Alerts that cannot be read never stop a
  merge. Recommend `warn`; `block` if the repository already requires the code scanning check. Changes:
  `[git] code_scanning`.

## 6. PR title and commit conventions

- Evidence: written conventions, recent history, a title or commit check in CI.
- Recommend: record what the team does today. swfactory titles a task's PR `CHG-N.M: <task title>`:
  if a CI check or the team demands another format, say that PRs need retitling before merge.
- Alternatives: another convention; none.
- Changes: `docs/conventions.md`, `## Commits and branches`.

## 7. Providers and models

- Evidence: the providers installed (`doctor`'s `agents`) and the catalog
  (`swfactory models --json`). Show the catalog. When there is no catalog for a provider, say that
  its model ids could not be checked against the catalog.
- Ask which providers the team uses, which implements and which reviews by default (the same one
  is fine), and for each provider the model and effort of each role. Write model ids in the exact
  form the catalog has them, and never "correct" an id the person chose: ask.
- Recommend: per provider, `advisor` its strongest model, high effort; `lead` a mid model
  (Sonnet-class), medium effort, the strongest only where most tasks are hard; `reviewer` a mid
  model, medium effort; `worker` the lightest model, low effort.
- For `antigravity` suggest Gemini models. Today: `advisor` `gemini-4-neon`, high; `lead` and
  `reviewer` `gemini-4-neon`, medium (`gemini-4-hydrogen` to spend less); `worker`
  `gemini-4-hydrogen`, low. `gemini-4-carbon` is the most expensive: not by default. Names change:
  check them in the catalog's `antigravity` entry.
- For `grok` suggest, today: `advisor` `grok-4.7`, high; `lead` `grok-4.7`, medium; `reviewer` and quick
  work `grok-4.7-build-fast`, medium; `worker` the lightest model in the catalog, low. Check them in the
  catalog's `grok` entry.
- Alternatives: another model or effort per role; leave a role empty for the agent's own default;
  leave `[agents] lead` empty to be asked at each launch.
- Changes: `[agents] lead`, `reviewer`; `[models.<provider>]` `lead`, `lead_effort`, `reviewer`,
  `reviewer_effort`, `advisor`, `advisor_effort`, `worker`, `worker_effort` (an effort only counts
  next to its model). `init` moves the old `agents.*_model` / `*_effort` keys there.

## 8. Where agents open

- Evidence: `doctor`'s `terminal` (what would open now) and `orca` (whether Orca is installed and
  running).
- Recommend: `orca` when the team always works in Orca, `auto` otherwise. Trap: with `auto`, if
  Orca is closed the agent opens in the system terminal, which may use another profile, so the
  person may not find the session.
- Alternatives: `auto` (Orca when running, else system terminal, else `manual`), `orca`, `manual`
  (prints the command to run), or a terminal name (`windows-terminal`, `console`, `macos-terminal`,
  `ptyxis`, `gnome-terminal`, `konsole`, `xfce4-terminal`, `x-terminal-emulator`, `xterm`).
- Changes: `[terminal] open`.

## 9. Review modes

- Evidence: how risky the code is, how the team reviews today, and repo rules a reviewer must check
  that live outside `AGENTS.md`/`docs/conventions.md` (a review checklist, security rules).
- Recommend: `auto` (each task's design decides); list such rule files in `instructions`.
- Alternatives: `always` or `never`; more or fewer failed rounds.
- Changes: `[review] mode`, `max_failed_rounds`, `instructions` (repository file paths the reviewer
  reads and applies).

## 10. Deploy environments

- Evidence: deploy workflows, `deploy*` targets, scripts, docs; GitHub environments in workflows.
- Recommend: declare only environments the repo shows, with the command the person uses. Never
  invent one, never run it, never assume it is isolated from production.
- Alternatives: none declared; add `deploy_check`, `start_command`, `stop_command`,
  `reset_command`.
- Changes: `[[environments]]` with `name`, `tier`, `isolated_from_production` (only if the person
  confirms), `agent_may_act_freely`, `deploy_command` (`{sha}`, `{ref}` and `{tag}` stand for the
  commit, the base branch and the first version tag containing it, for example
  `make deploy SHA={sha}`).

## 11. Approval categories

- Evidence: rules that ask for a person's OK, risky paths (migrations, auth, billing, CI).
- Recommend: one category per rule found, with narrow paths.
- Alternatives: leave the rule to the reviews; none.
- Changes: `[approvals.categories.<name>]` with `description`, `paths`, `content_patterns`: a task
  touching them cannot finish until the person approves that category.

## 12. Sensitive data

- Evidence: public repository, content gates in CI, rules in the docs. An approved design is
  committed to the base branch directly, with no PR or CI in front of it.
- Recommend: when there is a risk, the repo changes that fit it: a local check running the same
  gate, an approval category, a rule in `AGENTS.md`. Name what stays unprotected.
- Alternatives: any subset of them; accept the risk.
- Changes: `[checks]`, `[approvals.categories]`, `AGENTS.md`, a script. swfactory itself adds no
  content filter beyond masking secrets.

## 13. Decision records

- Evidence: `detected_adr_location`, the current folder, how records are named and superseded.
- Recommend: keep records where the team has them; `docs/decisions/` otherwise.
- Alternatives: another folder; package docs added to `[memory] paths` in a monorepo.
- Changes: `[docs.adr] dir`, `filename_regex`, `superseded_marker`.

## 14. Quieter, cheaper agent sessions

- Evidence: `doctor --full`'s `agent_settings` (what each provider's settings file has, lacks or sets
  differently) and the `agent_settings` item of `init --plan`.
- Recommend: yes. Less chatter and shorter tool output in every agent's context.
- Alternatives: no (it also changes the person's own sessions in this repository, and can be undone
  by removing the keys).
- Changes: `env` in `.claude/settings.json`; `.codex/config.toml` (loads only in trusted projects).
  Antigravity and Grok have no such file: nothing changes for them.
  Values already set are kept. A "no" is `--exclude agent-settings` on apply, which records
  `[init] agent_settings = "declined"` so it is not proposed again.

## Beyond the list

Ask more whenever the investigation or an answer calls for it, in the same block shape:
- a follow-up an answer opens (a new environment named, a check to write, a rule to record);
- what is specific to this repository and shapes how tasks run: a generated file that must be
  committed, a step only CI runs, a custom test selection, a second base branch, a monorepo
  package with its own rules;
- facts that disagree (the docs say one thing, the Makefile or CI another): show both and ask
  which holds;
- anything you would otherwise have to guess.

Never skip one of the fourteen because it looks answered; never invent a question to fill space.
