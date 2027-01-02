# Preparing a repository: `/factory-init`

What `/factory-init` investigates, asks, writes and tries when it prepares or updates a repository.

Run it once per repository, and again whenever you upgrade swfactory. (Once per machine you
also run `swfactory install-skill`, so `/factory-init` exists before the repo has swfactory; see
[Getting started](getting-started.md#installing).)

Upgrading the CLI doesn't change a repository's skills: after it, run `/factory-init` there with no
task in progress (running tasks keep their own copy). `swfactory doctor` warns when they don't match.

**What happens.** It can take a while and use many tokens: the aim is that your first tasks meet
no friction. Your feedback drives it, and every change it proposes comes with its reason.

1. **Analysis, without changing anything.** `swfactory doctor` reports Git, host CPU cores and memory
   (`machine`), the terminal agents will open in (`[terminal] open`, and what it resolves to now),
   Orca when it is installed (it is optional), the agents installed and whether each one trusts the
   repository, `gh`, the projects of the repository and the commands they offer, proposed `[checks]`
   (from config, `Makefile` or `justfile` targets first, `package.json` including `bun`, Python tools with `uv run`/`poetry run`/`pdm run` and lockfiles, `go.mod` or `Cargo.toml`), `setup_hint` (an install command from the root lockfile when `[workspace] setup`
   is not set), CI jobs (and
   `ci_parallel_tests`, whether CI runs `pytest` with `-n` or `--shard` while the local test
   command does not), Compose services, worktree hooks, GitHub's settings, instructions and
   documentation, and a previous swfactory installation.
2. **Investigation.** The agent sends subagents (through
   [`/factory-swarm`](status.md#fanning-out-research-or-review-factory-swarm)), on a lighter model,
   to study one area each: stack and commands; tests, services and per-worktree isolation; CI;
   GitHub and integration; docs, conventions and rules; and the existing setup. When reading is not
   enough, one may run commands, only in a throwaway workspace and never a deploy. If a service has
   to be started, the agent says why and stops only what it started. It checks what matters itself.
3. **Decisions.** It asks all of them, every time, each with what it found, its recommendation,
   the alternatives and what the answer changes: language; each check (test, lint, typecheck and
   build are always proposed, or it says why one is missing; folder, time limit); what
   CI proves (`ci = true` with `quick` and `[verify] after_update = "ci"` when CI runs the check on every pull request); `ready`, `exclusive`, `max_parallel`, worktree isolation (`[workspace] setup` from `setup_hint`), and `[pilot] max_running`; cleanup after merge and (when the repository uses it) code scanning; PR
   title and commit conventions; providers, and the model and effort of each role; where agents open; review modes; deploy
   environments; approval categories; sensitive data; where decision records live; and quieter, cheaper agent
   sessions. For checks it also suggests quieter forms of the commands (`pytest -q --no-header -rN
   --tb=short`, `ruff check --output-format=concise`, `mypy --no-pretty --hide-error-context`,
   `npm test -- --silent`, `eslint --format=unix`); none is rewritten without your OK. Sensitive
   data (a public repository, content gates in CI, a rule in the docs) is handled with changes to
   your repository, such as a local check, an approval category or a rule in `AGENTS.md`. For fixed
   ports and shared services, init proposes per resource whether to do **nothing** (dynamic port,
   Testcontainers, SQLite), **isolate** each task workspace (mapping `[workspace.env]` with
   `{number}`, `{id}` and `{port}`..`{port+9}`, plus setup/archive hooks and small repo defaults if
   needed), or **serialize** access (`[verify] exclusive` for a shared resource that cannot be parameterised,
   `[verify] max_parallel` for test collisions or CPU and memory contention, or
   `[[environments]]` with `env lock` for manual use). Every task workspace receives
   `SWFACTORY_WORKSPACE_NUMBER`, `SWFACTORY_WORKSPACE_ID` and `SWFACTORY_PORT_BASE` (never set in
   the main checkout).
4. **One plan**, with the agreed configuration values and repository changes (Makefile targets,
   scripts, workspace hooks, rules), and these lists (plus, for a repository already prepared,
   the config changes below):
   - **Create**: skills, `AGENTS.md`, a minimal `CLAUDE.md`, `docs/` adapted to the repo size,
     `.factory/config.toml`, the approval permission rules, a `.gitignore` entry.
   - **Modify**: small patches to existing files, shown as a diff.
   - **Delete**: each item with its reason. These can be swfactory leftovers, empty docs,
     duplicated or contradictory instruction files, or files of tools no longer used. Never code,
     tests, CI, secrets, decisions or working agreements.
   - **Respect**: what stays untouched, and why.
   - **Migrate**: what another workflow left in the repo: instruction files of other tools
     (`.cursorrules`, `GEMINI.md`…), skills, agents and commands that are not swfactory's, task or
     progress trackers (`TODO.md`, `ROADMAP.md`, `tasks/`…) and a `docs/README.md` index. The agent
     reads each one and proposes keeping it, moving what is worth keeping into `AGENTS.md` or
     `docs/` and deleting it, or deleting it. From a tracker it lists the pending work, so you can
     turn each item into a design.

   Plus, only when Orca is installed and `[terminal] open` is `auto` or `orca`, the Orca actions:
   register the repo, show its workspaces, install or update Orca's skills. Without Orca the plan
   is the same minus these, and writes `[terminal] open = "auto"` and `[git] base` to the config.

   Plus the **trust** of the repository, for each installed agent that does not have it yet (items
   `trust-claude`, `trust-codex` and `trust-grok`, which you can leave out): the first launch of an agent in a
   new folder stops at "do you trust this folder?", which an agent nobody is watching cannot
   answer. On your confirmation, init marks the repository's main checkout as trusted in the
   agent's own settings:
   - Claude Code: `projects["<repository>"].hasTrustDialogAccepted = true` in `.claude.json`, in
     `$CLAUDE_CONFIG_DIR` if set, else in your home folder; and in the home of each Orca account
     when agents open in Orca (Orca runs Claude with `CLAUDE_CONFIG_DIR` set to it). Task workspaces
     (which live beside the checkout) inherit it.
   - Codex: `[projects."<repository>"]` with `trust_level = "trusted"` in `config.toml`, in
     `$CODEX_HOME` or `~/.codex` (the key Codex itself writes: the canonical path). Task workspaces
     inherit it.
   - Grok: `[folders."<repository>"]` with `trusted = true` in `trusted_folders.toml`, in
     `$GROK_HOME` or `~/.grok`. Each task workspace is trusted at launch with `--trust`.

   It changes nothing else in those files; before changing one, it copies it next to itself as
   `<file>.swfactory-bak-<date>-<time>` (the same permissions; they may hold credentials, so delete
   the backup when you are happy; `init --restore` does not cover it), and a file it cannot parse
   is left alone with a warning. Claude rewrites `.claude.json` while it runs, so close Claude
   sessions that use that configuration before applying. Nothing is done for an agent that is not
   installed or that already trusts the repository.
   Antigravity has no trust item: swfactory gives it the folder's trust on each launch it makes, so
   nothing about trust is written in its own settings. If you open `agy` by hand, it asks once.

   For Antigravity it offers instead the **allow rules** that let its agents commit outside its
   sandbox every time, without stopping to ask (item `rules-antigravity`, which you can leave out): `command(swfactory)`, `command(git add)`,
   `command(git commit)` and `command(git switch)`, added to `permissions.allow` in
   `~/.gemini/antigravity-cli/settings.json`. Only the missing ones are added, with the same backup and
   the same care as trust. They apply to every repository on the machine; see
   [limits](limits.md#antigravity) for what runs outside its sandbox.

   Init also adds Antigravity's **approval guard**: a `swfactory-approvals` entry in
   `.agents/hooks.json` (a `PreToolUse` hook that makes it ask before approving or rejecting a
   design). Your other hooks stay as they are; a file that is not valid JSON is left alone and reported.
   For Grok it writes the global [hook file](safety.md), `~/.grok/hooks/swfactory.json`.
   And the **task workspaces** of live tasks whose branch has older swfactory skills: it writes the
   current ones there and commits only those files on the task's branch, so a lead relaunched in
   that workspace (requested changes, recovery) finds `/factory-build`. swfactory's own skill
   files never make a review stale.
5. **You confirm once.** You can leave items out ("everything except deleting X"; Spanish works
   too: "todo menos borrar X"). If you only want to see the plan, say "only the analysis" (or "solo
   el análisis").
6. **It applies the plan.** Everything it modifies or deletes is first copied to
   `.factory/state/backups/<timestamp>/`. Then it writes the files, the agreed configuration values
   and repository changes.
7. **It tries the result** with [`swfactory init --trial`](#trying-the-setup-and-the-checks), on
   every run except "only the analysis", and again after later edits to checks, `ready` or the
   setup hook. It names the commands before running them, then reports each check's result and
   seconds. It is not done while `doctor` still warns about the trial, unless you accept the
   failure. For each failure it diagnoses, proposes a fix, applies it with your OK and tries again. The measured
   durations may change what you decided to leave to CI.
8. **It documents and sums up.** It fills `AGENTS.md` and `docs/` from the real code, marking what
   it could not confirm, and ends with the decisions, the durations, what only CI checks and the
   remaining risks.
9. **Nothing is committed.** Review the diff and commit it **on the base branch** (usually `main`),
   or on a branch and a pull request if the base branch requires pull requests (or ask the agent to).
   Approvals and task workspaces start from the base branch, so with a pull request, start
   `/factory-design` once it is merged.

**Quieter, cheaper agent sessions.** Tool output and agent chatter are most of an agent's context,
so the plan proposes these settings for the providers you use. They also apply to your own sessions
in the repository.

- Claude, `env` in `.claude/settings.json`: `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false`,
  `CLAUDE_CODE_ENABLE_AWAY_SUMMARY=0`, `CLAUDE_CODE_DISABLE_AGENT_PROGRESS_SUMMARIES=1`,
  `CLAUDE_CODE_GOAL_CHECKIN_MINUTES=0`, `BASH_MAX_OUTPUT_LENGTH=12000`.
- Codex, `.codex/config.toml` (loads only in projects Codex trusts): `tool_output_token_limit =
  12000`, `model_reasoning_summary = "none"`, `model_verbosity = "low"`.
- Antigravity and Grok have no such file: nothing is changed for them.

They are merged into what the file already has, with a diff and a backup. A value you set
differently is kept and reported. Say no and `/factory-init` excludes them (`--exclude
agent-settings`) and records `[init] agent_settings = "declined"`, so it does not ask again; set it
to `"propose"` to see the proposal again. `swfactory doctor --full` reports which values are present.

**Size-adapted docs.** A small repository gets `AGENTS.md` and `docs/conventions.md`. A normal
one also gets `docs/index.md` (the index of the docs), `docs/product.md`, `docs/architecture.md`,
`docs/working-agreements.md` and `docs/decisions/` (with its own `index.md`, unless
`[docs.adr].dir` keeps decisions elsewhere). The root `README.md` is
for people: if the repository has none, a short one is created and filled from the code. Indexes
are never called `README.md` inside `docs/`; running `/factory-init` again renames the old
`docs/decisions/README.md` and fixes the links to it.

**Running it again is safe.** It duplicates nothing, investigates again and asks every decision
starting from the current value. Files you customized since the last install
are shown as a diff and never overwritten without asking.

**Running it again reconciles `.factory/config.toml`.** Scalar keys in the main tables (`orca`,
`terminal`, `review`, `git`, `language`, `board`, `agents`, `verify`) that a newer swfactory knows and your
file lacks are added with their default value and a comment `# added by swfactory <version>:
default`; the plan lists them under `config`. Values already there are never changed. If a table is
written in a way a key can't be inserted into (an inline table), a warning asks you to add it by
hand. It also moves the 3.x `review.quality` / `review.conformance` to `[review] mode` and the
`agents.*_model` / `*_effort` keys to `[models.<provider>]` (`doctor` warns about what it could not
move). The plan also lists, under `obsolete`, workarounds in your repository that a current release
no longer needs (today: checks wrapped in `bash -c` or `sh -c`), each with the evidence and what to
do instead; they are suggestions and nothing is rewritten. Applying records the version in
`[init] swfactory_version`.

**Undo.** `swfactory init --restore <backup>` puts back what a run modified or deleted.

## Trying the setup and the checks

`swfactory init --trial` shows how a task's workspace will behave, before the first task finds out.
`/factory-init` runs it after applying; you can also run it yourself, with checks configured. The
init changes need not be committed.

`swfactory doctor` (and `init --apply`) warns while the checks were never tried, the commands,
their folders, `ready` or the setup hook changed since the last trial (`ci` and time limits don't
count), or the last trial failed. The warning goes away after a trial that passes.

1. It creates a workspace `swfactory-trial-<timestamp>` from the base branch (or from the current
   worktree's `HEAD` when run in a linked worktree; Orca is not needed) and runs the setup hook
   there, as for a task.
2. It copies in the current checkout's uncommitted changes (modified and untracked files that are not
   ignored; deleted ones are removed). `[workspace] copy` files still come from the main checkout.
   The setup hook runs before this copy, so it sees the committed files.
3. It runs `[verify] ready`, if set, and then every check, including `ci = true` ones, each with its
   time limit (`--timeout-minutes N` replaces them all). If `ready` fails, the checks are `not_run`.
4. It always removes the workspace (running the archive hook, whose failure is only a warning) and
   its branch. A trial that finishes (passed or failed) is recorded in the main checkout's
   `.factory/state/init-trial.json`, with what was tried (as a digest) and how each check ended,
   never its output. An interrupted trial records nothing.

With `--json` you get the workspace name, `branch` and `commit` (the start point that was tested,
before uncommitted changes were copied in), `setup` (`ran`, `failed` with the end of its output,
or `none` without a hook), the `copied` paths,
`ready`, each check's `command`, `ci`, `status` (`passed`, `failed`, `not_run` or `timed_out`),
`seconds`, `busy_cores` and `peak_memory_mb` (sampled on Linux, `null` elsewhere) and, unless it
passed, the end of its output, and `passed` overall. A failed check or setup still exits 0; a
missing config or checks, or a workspace that cannot be created, is an error.

---

← [Previous: Concepts](concepts.md) · [Back to the guide](../guide.md) ·
[Next: Designing a change](design.md) →
