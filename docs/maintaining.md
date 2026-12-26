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
   follow-up. Independent issues run in parallel; never two workers in one worktree.
5. **Review.** When a worker reports, the lead reads the whole diff, not the summary. It runs the
   tests of the touched modules, `ruff` and `mypy`. It fixes small things itself, or sends the worker
   a precise follow-up. Something unexpected found here (a wrong assumption, an older bug) is checked
   against real data before it is accepted.
6. **Pull request.** `uv run scripts/dev.py pr <worktree> --title ... --body ...` checks the title,
   commits with an `Assisted-by` trailer naming the worker, pushes and opens the pull request from the
   template: what and why, and each acceptance criterion with its proof.
7. **Land.** `uv run scripts/dev.py queue <pr>...` lands pull requests one at a time: up to date
   with `main`, the required checks green, squash-merged. It stops on a conflict or a red check, and
   reports macOS and Windows afterwards. Conflicts are resolved in the worktree, the touched tests are
   run again, and the pull request goes back into the queue.
8. **Clean and tell.** Remove merged worktrees and close the workers. Report to the person, pull
   request by pull request.

## Rules that matter

- The local run is the tests of the touched modules; the full suite runs in CI. CI on Linux gates
  the merge. macOS and Windows must be green on `main` before a release, and a red one is fixed
  right away.
- A change to a skill or role template bumps its `@N` mark (CI checks it). If two pull requests
  bump the same template, the second one to land takes the next number.
- A user-visible change adds a fragment under `changes/`: `<issue>.<added|changed|fixed|removed>.md`,
  one line each. The release joins them into `CHANGELOG.md` (`uv run scripts/dev.py changelog`).
- Workers inherit the critical rules of `AGENTS.md`. The lead checks those rules again in review.
- Never trust a worker's summary of what it ran: run the checks yourself.

## Settings

`.dev.local.toml` (git-ignored; example in `scripts/dev/dev.local.example.toml`) holds what is
personal: the default worker agent and model, how a worker is opened, how many run at once and
where worktrees go. Nothing personal goes into the repository.

## Tools

- `scripts/dev.py` (standard library only; `uv run` gives it Python 3.11+): `assign`, `launch`,
  `pr`, `queue` (`--clean`), `wait` (for checks of pull requests or `main`), `status`, `changelog`, `link`:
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

## Media and browser checks

Both use Playwright with staged data: no agent, `gh` or real `.factory/` state. Install Chromium
once with `uv run --with playwright playwright install chromium`.

- `uv run --with playwright --with pillow python scripts/dev/board_tour.py` regenerates the
  README's `docs/assets/board-tour.gif` after a visible board change.
- `uv run --with playwright python scripts/dev/board_shots.py [--out DIR]` saves screenshots of the
  main views, an open task, the dark theme and a phone width, to look at a UI change.
