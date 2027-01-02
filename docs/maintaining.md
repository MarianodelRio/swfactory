# Maintaining swfactory: a lead and its workers

How the maintainer works on this repository with agents ([ADR 0004](decisions/0004-lead-and-workers.md)).
Any agent can take either role; any contributor can work this way too. The rules of the repository
(`AGENTS.md`, [conventions](conventions.md), [contributing](../CONTRIBUTING.md)) still apply to
everyone.

## Roles

- **The person** (maintainer) talks freely with the lead: asks, wants something researched,
  decides, orders work, changes their mind. They decide what to build and anything with a trade-off;
  they give the OK for anything outward that is hard to undo (a version tag, deleting, posting
  outside the pull-request flow).
- **The lead** is the one agent session the person talks to. It does not write large changes
  itself. It researches (alone or with read-only helpers), designs, splits the work into issues,
  writes assignments, runs workers, reviews what they did, opens the pull requests, lands them and
  reports in plain words: what changed for a user, not which files.
- **Workers** are agents of any kind and model, as many as the machine allows. A worker gets one
  assignment and one worktree. It does not commit, push or use `gh`, and it ends with a report.
  Read-only helpers (a research question, one angle of a review) are workers too.

## The loop

1. **Understand.** Talk until the problem is clear. Research the code before proposing anything.
2. **Issue, then design only if needed.** A bug or feature gets an issue. A design is written only
   when something must be decided: the lead brings each decision to the person with its context,
   the options and a recommendation, and records the answer.
3. **Assign.** `uv run scripts/dev.py assign [<issue>] <slug>` makes the worktree and its
   assignment: the shared worker rules (`scripts/dev/assignment.md`) plus a short brief that points
   to the issue and to the exact design section. One topic per assignment; chores and refactors
   that need no issue can omit `<issue>` (or pass `-`).
4. **Launch.** `uv run scripts/dev.py launch <worktree> [--brief FILE]` starts the worker (in an
   Orca tab, a terminal or as a subagent, per `.dev.local.toml`). `--brief` replaces
   `.dev/assignment.md` (keeping the previous one as `.dev/assignment.<n>.md`) for a review or
   follow-up. Independent issues run in parallel; never two workers in one worktree. Run
   `uv run scripts/dev.py wait <worktree> [--timeout S]` in the background to block until the
   worker finishes instead of polling.
5. **Review.** When a worker reports, the lead reads the whole diff, not the summary. Optionally,
   `uv run scripts/dev.py review <worktree> --agent <provider>` launches a second, read-only
   reviewer of another provider against `git diff origin/main`, writing findings to `.dev/review.md`.
   The lead runs `uv run scripts/dev.py check <worktree>`: `ruff`, `mypy`, the template marks, the tests of the touched
   modules and the unit tier, one line each (about a minute). It fixes small things itself, or sends the worker
   a precise follow-up. Something unexpected found here (a wrong assumption, an older bug) is checked
   against real data before it is accepted.
6. **Pull request.** `uv run scripts/dev.py pr <worktree> --title ... [--body FILE] [--assisted-by ...]` checks the title,
   commits if the tree has changes with an `Assisted-by` trailer naming the worker, pushes, and opens the pull request
   (or prints its number if one already exists). Without `--body`, it builds the body from `.dev/report.md` following
   the pull request template: what and why, `Closes #N`, and each acceptance criterion with its proof.
7. **Land.** `uv run scripts/dev.py queue <pr>...` lands the pull requests as a set. Each one is
   squash-merged as soon as its required checks are green, in whatever order that happens. A branch is
   updated with `main` only when GitHub reports a conflict, or when a file the pull request changes was
   also changed on `main` since the merge base. The queue does not wait for `main`'s CI between merges;
   after the batch it reports that check, and macOS and Windows for each merge, without failing the run
   for them. A conflict, a red check or a timeout stops only that pull request. `queue --detach` runs
   this in a new session and logs it under `.dev/queue/`; `status` shows each run and its last line.
   `--clean` removes merged worktrees. Conflicts are resolved in the worktree, the touched tests are
   run again, and the pull request goes back into the queue.
8. **Clean and tell.** Remove merged worktrees and close the workers. Report to the person, pull
   request by pull request.

## Rules that matter

- The local run is the tests of the touched modules, with `SWFACTORY_ORCA=/nonexistent/orca uv run pytest -q -o addopts= -m unit` as an optional fast local safety net when touching shared modules; the full suite runs in CI. CI on Linux gates
  the merge. macOS and Windows must be green on `main` before a release, and a red one is fixed
  right away.
- A change to a skill, role or prompt template bumps its `@N` mark (CI checks it). If two pull requests
  bump the same template, the second one to land takes the next number.
- A user-visible change adds a fragment under `changes/`: `<issue>.<added|changed|fixed|removed>.md`,
  one line each. The release joins them into `CHANGELOG.md` (`uv run scripts/dev.py changelog`).
- Workers inherit the critical rules of `AGENTS.md`. The lead checks those rules again in review.
- Never trust a worker's summary of what it ran: run the checks yourself.

## Running many workers

- **How many.** As many as the machine takes. `dev.py launch` and `dev.py start` wait while free
  memory is below `[worker] min_free_mb` (default `1200`) or the 1-minute load average exceeds
  `[worker] max_load` (default `2` × cores); pass `--no-wait` to skip the guard. `dev.py assign`
  copies the main checkout's `.mypy_cache` and `.ruff_cache` into new worktrees so worker checks
  run incrementally. The local run is only the touched tests, so a worker takes minutes, and CI
  (about two minutes on Linux) is the bottleneck, not the machine. A full suite run locally by
  several workers at once is what slows everything down.
- **Start and monitor.** `uv run scripts/dev.py start <issue|-> <slug> --brief <file> --agent <A> --model <M>`
  assigns, guards, and launches in one step. `uv run scripts/dev.py reports` lists one line per
  worker worktree (slug, agent, running / report ready / PR # and CI state); `--close-done` closes
  the Orca terminals of read-only workers whose `.dev/report.md` is ready.
- **Order.** Pull requests that touch the same files land one after another. Plan the order before
  assigning. A change that rewrites imports everywhere (a folder move) goes alone, with no other
  pull request open.
- **Bring a worker up to date.** `uv run scripts/dev.py rebase <worktree>` puts the uncommitted work
  on the latest `main`. It merges the board's language catalogs by itself and stops on any other
  conflict. A file both sides deleted from (two splits of the same module): keep neither old block,
  and take the union of the imports. Then run the touched tests again.
- **Generated lists.** `tests/test_structure.py` keeps allow-lists that only shrink and the size
  limit of each large file. After a rebase, regenerate them with `uv run python tests/test_structure.py
  --write`. Never raise a size limit: make the code shorter or split the file.
- **After a restart.** Worktrees and their uncommitted work survive. Add a short "Resume note" at
  the end of the worker's `.dev/assignment.md`, saying what was done and what is left, and launch it
  again.
- **Notes.** Keep the lead's running notes (status, decisions, what to do next) outside the
  repository, or under `.dev/`, which git ignores. The repository holds only what everyone needs.

## Reviewing a worker's change

What reviews of worker changes keep finding, besides the checks of `dev-review`:

- **Reads that became strict.** `record.get("x")` turned into `record["x"]`. A type checker allows both,
  but an old or partial task record without the key now raises. Keep the old way of reading unless
  the key is always there.
- **New calls on the way.** A probe or check added before an existing call (for example asking
  whether Orca is ready before reading its accounts) changes what runs and when. Compare the fake
  `orca` and `gh` call logs of the tests before and after.
- **Made-up test data.** A fixture with a key a real record never has, or a value it never takes.
  The test suite checks the shape of task records (`allow_unknown_record_keys` marks the rare test
  that needs a broken one). Fix the fixture, not the check.
- **Two sources of truth.** The same sentence, list or rule written twice (an English string and its
  translation key, a CLI table and a doc table). Ask for one source that the others come from.
- **Weakened guards.** A raised size limit, a test loosened to pass, a warning silenced. Send it back.
- **Output.** When the change could alter what a command prints, compare its output before and after
  in a throwaway git repository: `HOME` and the repository in a scratch folder, and
  `SWFACTORY_ORCA=/nonexistent/orca`.
- **What the worker could not run.** Some agents work in a sandbox without `git`. Read the diff
  yourself and run its tests.

## Large refactors

- **Pure moves go alone.** A pull request that only moves code changes nothing else, so it can be
  checked mechanically: `uv run scripts/dev.py moved --from old.py --to new.py,other.py` compares
  every definition before and after.
- **Folder moves** use `scripts/dev/move_modules.py` (see Tools). Run the full suite locally before
  the pull request: it touches almost every file, and a few things (imports inside strings, paths
  built from `__file__`) only fail at run time.
- **After the merge**, add the squash commit to `.git-blame-ignore-revs` so `git blame` skips it.
- **Code scanning.** Fix real alerts (a regular expression that can backtrack, for example). Dismiss
  false positives with the reason; a pure move often re-reports old alerts as new ones.

## Settings

`.dev.local.toml` (git-ignored; example in `scripts/dev/dev.local.example.toml`) holds what is
personal: the default worker agent and model, how a worker is opened, how many run at once and
where worktrees go. Nothing personal goes into the repository.

A worker can be Claude Code, Codex, Antigravity or Grok (`launch --agent`). Codex runs interactively
in the worktree with its workspace-write sandbox and `-a never` so approvals cannot stall it. Use
`--read-only` for Codex, Antigravity or Grok research and review workers. Antigravity and Grok also
use deny rules (`scripts/dev/antigravity-*.json`, `scripts/dev/grok-rules.json`). Grok always runs
interactively: `grok -p` bills API credits, not the person's subscription.

For the configured default agent, `[worker] model` selects the implementation model. When Codex is
the default, `read_only_model` optionally selects a different model for `--read-only`; `--model` overrides either.
The example selects `gpt-6.1-terra` and `gpt-6.2-sol` for Codex. When Codex effort is set by
`--effort` or `[worker] effort`, launch writes an effort-specific `swfactory-effort-<effort>.config.toml`
profile in `CODEX_HOME` (or `~/.codex`) and selects it with `-p`. A conflicting existing profile
is left untouched and stops the launch. Codex requires a writable Codex home for this setting.

## Tools

- `scripts/dev.py` (standard library only; `uv run` gives it Python 3.11+): `assign`, `launch`,
  `pr`, `queue` (`--clean`, `--detach`), `wait` (for checks of pull requests, `main`, or a worker worktree), `status`, `check`,
  `changelog`, `link`:
  - `wait <worktree> [--timeout S]` — block until `.dev/report.md` is newer than the assignment or the Orca terminal is gone/idle, then print the report's first lines and `git status --short`.
  - `review <worktree> --agent <provider> [--model M] [--same]` — launch a read-only second-provider reviewer against `git diff origin/main`, writing findings to `.dev/review.md`.
  - `read <worktree> [--lines N]` — print the last N non-empty lines from the worker's Orca terminal.
  - `rebase <worktree>` — rebase a worker's uncommitted work onto `origin/main` (auto-merging `i18n/*.json` keys).
  - `clean <worktree> [--force]` — close the saved Orca terminal, remove the worktree, and delete its merged branch.
  - `moved --from A.py[,B.py] --to C.py[,D.py]` — compare top-level ASTs across pure module moves or splits.
- Skills under `.agents/skills/`: `dev-lead` (this loop) and one per step: `dev-issue`,
  `dev-design`, `dev-build`, `dev-review`, `dev-release`, `dev-github`. Claude Code finds them
  after `uv run scripts/dev.py link`.
- `uv run scripts/dev/move_modules.py OLD=NEW...` moves modules into other packages (`output=core.output`)
  and rewrites every import, dotted name, source path and `tests/test_structure.py` allow-list that names
  them. Bound names are kept, so code that uses a module is untouched. It is idempotent: after a conflicted
  rebase, run it again. Then `uv run ruff check --fix .` for import order. Use it alone, with no other PR
  open on the files it touches, and add the squash commit to `.git-blame-ignore-revs` afterwards.

## Trying a full cycle locally

`scripts/dev/local_gh.py` stands in for `gh`, so a whole cycle (publish, CI, merge) runs against a
local bare repository, without GitHub. In a scratch folder, make a bare `origin.git`, clone it, commit
a small project with its `.factory/config.toml`, and set:

```bash
export SWFACTORY_GH='["/path/to/python3.11", "/path/to/swfactory/scripts/dev/local_gh.py"]'
export SWFACTORY_LOCAL_GH_DIR=/path/to/scratch/gh   # its pull requests and check results
export SWFACTORY_ORCA=/nonexistent/orca             # without Orca
```

The variables must reach the board and the agents, so set them before starting either. CI is the
`[checks]` of the pull request's head, run in the background in a temporary clone (the logs are under
`$SWFACTORY_LOCAL_GH_DIR/checks/`), and `pr merge` really merges into the bare repository. Failed
checks serve their logs via `run view --job`, so the CI fix can be tried locally. Branch rules,
code scanning and the repository's GitHub settings answer "not available".

## Media and browser checks

Both use Playwright with staged data: no agent, `gh` or real `.factory/` state. Install Chromium
once with `uv run --with playwright playwright install chromium`.

- `uv run --with playwright --with pillow --with imageio-ffmpeg python scripts/dev/board_tour.py`
  regenerates the README's board tour, `docs/assets/board-tour.mp4` (dark theme, 2x; `--out x.gif` or
  `--theme light` for the others), after a visible board change. GitHub plays only uploaded videos:
  drag the MP4 into a comment box on github.com, copy the `github.com/user-attachments/...` link it
  gives without posting, and put it in the README.
- `uv run --with playwright python scripts/dev/board_shots.py [--out DIR]` saves screenshots of the
  main views, an open task, the dark theme and a phone width, to look at a UI change.
