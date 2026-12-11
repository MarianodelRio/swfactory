# Preparing a repository: `/factory-init`

What `/factory-init` analyzes, proposes and writes when it prepares or updates a repository.

Run it once per repository, and again whenever you upgrade swfactory. (Once per machine you
also run `swfactory install-skill`, so `/factory-init` exists before the repo has swfactory; see
[Getting started](getting-started.md#installing).)

Upgrading the CLI doesn't change a repository's skills: after it, run `/factory-init` there with no
task in progress (running tasks keep their own copy). `swfactory doctor` warns when they don't match.

**What happens:**

1. **Analysis, without changing anything.** It looks at Git (branch, pending changes, worktrees),
   Orca (version, whether it is open, local, the repo registered), the agents Orca finds, `gh`, the
   stack, and the commands for test, lint, typecheck and build. It also looks at existing
   instructions and documentation, and at a previous swfactory installation. If it can't find a
   check command, it asks you: a task cannot be finished until at least one check is configured.
2. **One plan with four lists** (plus, for a repository already prepared, the config changes
   below):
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

   Plus the Orca actions: register the repo, set its base branch, install or update Orca's skills.
   And the **task workspaces** of live tasks whose branch has older swfactory skills: it writes the
   current ones there and commits only those files on the task's branch, so a lead relaunched in
   that workspace (requested changes, recovery) finds `/factory-build`. swfactory's own skill
   files never make a review stale.
3. **You confirm once.** You can leave items out ("everything except deleting X"; Spanish works
   too: "todo menos borrar X"). If you only want to see the plan, say "only the analysis" (or "solo
   el análisis").
4. **It applies the plan.** Everything it modifies or deletes is first copied to
   `.factory/state/backups/<timestamp>/`. Then it writes the files and fills `AGENTS.md` and
   `docs/` from the real code, marking what it could not confirm.
5. **Nothing is committed.** Review the diff and commit it **on the base branch** (usually `main`),
   or ask the agent to. Approvals and task workspaces start from that branch.

**Size-adapted docs.** A small repository gets `AGENTS.md` and `docs/conventions.md`. A normal
one also gets `docs/index.md` (the index of the docs), `docs/product.md`, `docs/architecture.md`,
`docs/working-agreements.md` and `docs/decisions/` (with its own `index.md`, unless
`[docs.adr].dir` keeps decisions elsewhere). The root `README.md` is
for people: if the repository has none, a short one is created and filled from the code. Indexes
are never called `README.md` inside `docs/`; running `/factory-init` again renames the old
`docs/decisions/README.md` and fixes the links to it.

**Running it again is safe.** It duplicates nothing. Files you customized since the last install
are shown as a diff and never overwritten without asking.

**Running it again reconciles `.factory/config.toml`.** Keys that a newer swfactory knows and your
file lacks are added with their default value and a comment `# added by swfactory <version>:
default`; the plan lists them under `config`. Values already there are never changed. If a table is
written in a way a key can't be inserted into (an inline table), a warning asks you to add it by
hand. The plan also lists, under `obsolete`, workarounds in your repository that a current release
no longer needs (today: checks wrapped in `bash -c` or `sh -c`), each with the evidence and what to
do instead; they are suggestions and nothing is rewritten. Applying records the version in
`[init] swfactory_version`.

**Undo.** `swfactory init --restore <backup>` puts back what a run modified or deleted.

## Trying the setup and the checks

`swfactory init --trial` shows how a task's workspace will behave, before the first task finds out.
Run it after applying, with checks configured; the init changes need not be committed.

1. It creates an Orca workspace `swfactory-trial-<timestamp>` from the base branch, so the setup
   hook runs as it does for a task.
2. It copies in the main checkout's uncommitted changes (modified and untracked files that are not
   ignored; deleted ones are removed). A changed `orca.yaml` is copied too, but its setup hook only
   runs once committed.
3. It runs `[verify] ready`, if set, and then every check, including `ci = true` ones, each with its
   time limit (`--timeout-minutes N` replaces them all). If `ready` fails, the checks are `not_run`.
4. It always removes the workspace (running the archive hook, whose failure is only a warning) and
   its branch. Nothing is recorded.

With `--json` you get the workspace name, `setup` (`ran`, `failed` with the end of its output,
`none` without a hook, or `unknown` when its terminal could not be followed), the `copied` paths,
`ready`, each check's `command`, `ci`, `status` (`passed`, `failed`, `not_run` or `timed_out`),
`seconds` and, unless it passed, the end of its output, and `passed` overall. A failed check or
setup still exits 0; a missing config or checks, or a workspace that cannot be created, is an error.

---

← [Previous: Concepts](concepts.md) · [Back to the guide](../guide.md) ·
[Next: Designing a change](design.md) →
