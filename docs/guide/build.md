# Building a task: `/factory-build`

How a task is launched, what the lead agent does, and how verification, reviews, memory, finishing
and publishing work. Also covers quick changes without a design.

From your main session (the repository's main checkout):

```
/factory-build CHG-1.1 with claude, review claude
```

"with" names the provider of the **lead agent** and "review" the provider that **reviews**
(`claude`, `codex`, `antigravity` or `grok`; "gemini" and "agy" mean `antigravity`); the Spanish "con" and "revisa" work too. What you leave out comes from
the board's [⚙ Config](board.md#config-and-usage) for this computer, then `[agents]` in `.factory/config.toml` (the reviewer is the lead's provider when unset); if no lead is
set there either, it asks once and suggests your last choice.

Models and efforts are not chosen at launch: they are the repository's, in
[`[models.<provider>]`](configuration.md#models-per-provider). swfactory turns "opus 5.5" into the
model's id with Orca's model catalog (`swfactory models` lists them) and refuses a model or effort it
doesn't know, showing the ones it does. Without the catalog, a name is completed to the provider's id
scheme when it follows it: Claude's ("opus 5.5" and "opus-5.5" are `claude-opus-5-5`; aliases such
as `Opus` become `opus`) and OpenAI's for Codex ("GPT 6.1 Sol" is `gpt-6.1-sol`); for Antigravity only Gemini models are offered; Grok's models come from `grok models`, with or without
Orca; any other name is
passed as written.

**Several at once.** `/factory-build 1.1 1.2`, `/factory-build CHG-1` (its ready tasks) or "launch
all the ready ones" (Spanish: "lanza todas las ready"): it lists which tasks will start and which
can't (and why), warns when two of them may touch the same files, asks once, and launches each in
its own workspace.

**What happens:**

1. It checks that the task is `ready`. If it is `pending`, it tells you why, for example "waiting
   for CHG-1.1 to be merged into main".
2. It **claims** the task (only one agent can), fetches `origin`, and creates a Git worktree
   (`<repo>-worktrees/<task>-<title>`, or under `workspace.root`) with its own branch from the latest
   `origin/<base>`, copying the files of `workspace.copy`.
3. It **launches the lead agent** in that workspace, in a terminal (Orca when running, your
   system's, or with `manual`, one you open yourself: see [`[terminal] open`](configuration.md)).
   If the repo has a setup hook (`workspace.setup` or `orca.yaml`), it runs first in that terminal
   and the agent starts only if it succeeded; otherwise the terminal says so and
   `swfactory task setup <task>` runs it again. When Orca is running, a card appears in its sidebar;
   either way, your main session is free for other things.

Open that terminal (or the workspace from Orca's sidebar)
whenever you want to watch the agent or talk to it.

## What the lead agent does

It starts from the task's `brief` and the parts of the design that concern it, which `swfactory task show`
gives (`brief`, `design_sections`, `design_path`): the goal and scope, the task's own criteria, the
constraints, and the paragraphs of the approach and implementation notes that name the task or a directory
of its `scope`. It opens the whole design only when they are not enough. It reads the project docs, then works according to the task's complexity:

| Complexity | Flow |
|---|---|
| `trivial` | Implement → checks |
| `normal` | Short plan → tests first → implement → checks → reviews |
| `complex` | Plan with a planner subagent → small steps with checkpoints → checks → reviews |

Along the way it:

- **Checkpoints** after each significant step (what it did and what comes next). That is when it
  reads any notes you left.
- **Commits** each coherent step on the task branch.
- **Stops and blocks the task** (`swfactory task block --suggest ...`) if something needs a
  decision (continue, set aside as an idea, or request a design change with `swfactory task redesign`),
  instead of improvising.
- **Saves out-of-scope problems as ideas** (`swfactory idea add --from <task> --file <path:line> --title "…"`)
  instead of fixing them or blocking the task, and tells you when finishing.

## Verification and evidence

`swfactory task verify` runs the project checks and each AC command **in the task's workspace**,
and saves the output as evidence, in a new folder for each run (`evidence/<task>/<time>/`), so the
output of an earlier run is never overwritten. Commit before verifying: `task verify` refuses to run
when behavioral files have uncommitted changes unless `--only` or `--dirty` is passed (documentation
and Factory-only edits do not refuse, and checks run with uncommitted changes still do not count for
finishing). If the workspace changed `.factory/config.toml`, `task verify` also validates it first
and fails with `config_invalid` if the installed swfactory refuses it.

It answers with one line, and the end of a failing command's output (20 lines) goes to stderr:

```
CHG-1.1 verify: PASS — ran 1, reused 3 checks; AC 5/5 verified; 142 s
CHG-1.1 verify: FAIL test (exit 1) — evidence: <path>; AC 3/5 verified (pending: AC-04, AC-05)
```

With `--json` it is `{status, ran, reused, failed, acceptance: {verified, deferred, total, pending}, seconds}`;
`--full` returns the previous data too: every execution, the checks and the criteria.

### Following a run

Before each execution `verify` prints one line to stderr,
`verify: running <execution id> (output: <evidence path>)`. The output (stdout and stderr together)
is written to that file as it arrives, so `tail -f <path>` shows whether a slow command is still
working. A program that buffers its own output when piped shows it later. A command that runs
longer than its [time limit](configuration.md#checks) is killed, with everything it started: it is
`failed` and its evidence ends with `timed out after N minutes`. That includes a command that exits 0
but leaves a background process holding its output: `verify` waits for that output until the limit,
so start such processes detached from the command's output.

`swfactory check` does the same, except that the file is temporary and removed at the end.

### What runs again

`verify` runs only what is not already proven for the code as it is. An execution is reused when it
`passed` on committed code, the checks, acceptance commands and memory paths are unchanged, its
evidence still exists, and only memory or docs have been committed since. After a code change, a
failure or a run with uncommitted changes, it runs again; so does everything while code is edited
and not committed.

- `swfactory task verify <task> --force` runs everything again.
- `swfactory task verify <task> --dirty` runs even when behavioral files have uncommitted changes (those results still cannot finish the task).
- `swfactory task verify <task> --quick` runs each check's `quick` command (plus non-CI checks named
  with `--only`) while iterating: it allows uncommitted changes, takes a verify slot, and records no
  evidence or task state.
- `swfactory task verify <task> --only test,ac:AC-02` runs only those executions, named
  `check:<name>`, `verification:<name>`, `ac:AC-NN` or by check name.

With `--only`, the other results are kept with the commit they ran on. One that no longer covers
the code makes the checks (and its criterion) `stale`, so `task finish` still requires every
execution to pass.

### Checks left to CI

A check with [`ci = true`](configuration.md#checks-proven-by-ci) is proven by the PR's CI. Without
`quick`, `verify` does not run it: its execution is `ci`, the criteria it verifies are `deferred`,
and the checks are `passed` when everything run locally passed. With `quick`, `verify` runs `quick` locally (passing records `status: "ci"` with `quick: {status, seconds, evidence}`;
failing fails `verify`), and `task finish` and the PR body say "related tests passed locally; full
suite in CI". `--only <check>` still runs the full command on request and records the result.
`task finish` accepts deferred checks with a warning naming them, the reviewer is told which
criteria are deferred, and the PR body says what its CI proves. **Do not merge that PR on red.**

`swfactory task show --full` reports `ci_checks`: `defer`, or `local` with `ci_checks_reason` when the
repository (`[verify] ci_checks = "local"`), the task (`ci_checks: local`) or a sensitive category
the branch touches requires the full command to run and pass locally (even when `quick` is set).

### Sensitive approvals

When the branch touches a category of `[approvals.categories]`, `swfactory task show` (also without
`--full`) lists it under `sensitive` with the files that trigger it and its state: `needed`,
`approved` or `outdated`. On the board, the card shows *Category approval* with **Approve category** when the agent waits for
the approval (`swfactory task wait <task> --approval`) or an approval expired, and the task's panel
lists the categories and files. You approve from the board (its dialog lists those files) or with
`swfactory task approve-category <task> <category> --note "<why>"`; a category the task does not
touch is refused. The approval covers those files at the approved commit: if one of them changes,
`task finish` asks again; changing any other file does not. Approvals from earlier versions stay valid.

### Manual criteria

For a `manual` criterion, the agent checks it itself when it can (a screenshot, a page snapshot)
and records the evidence. When it needs you (a UI to look at, a message on your phone, a production
check), the agent tells you what to look at and how, and records your answer. Each entry says whose
observation it is (`--by person` or `--by agent`, the default). Secret files are never accepted as
evidence.

Manual evidence belongs to the commit it was taken on: a later change in behavior makes it stale,
and the review does not start until it is renewed. When the later commits cannot affect
what was checked, the agent renews it with `swfactory task verify <task> --manual AC-NN --refresh
--reason "<why it still holds>"`, which records the reason and the previous commit. Otherwise the
check is done again.

For review coverage and shared verifications, see
[Verification internals](../internals/verification.md).

## Keeping a task up to date

Other tasks and quick changes keep merging while a task runs. `swfactory task show --full` reports
`behind`: the number of commits of the base branch that the task's branch does not contain, as of
the last fetch. The base is `origin/<base>`, or your local `<base>` when it already contains it
(local ahead, or no remote); the task's commits, scope warnings and reviews are compared with the
same one, so merging it never counts other tasks' work as this task's.

`swfactory task update <task>` fetches and merges the base into the task branch (never a rebase,
never a force push). It refuses uncommitted changes (`workspace_not_clean`). On a conflict it
leaves the merge in progress and lists the files: resolve them, `git add`, `git commit`. It changes
neither the task's state nor the design's approval. What has to be repeated depends on what came in
from the base (one rule, [ADR 0002](../decisions/0002-one-freshness-rule.md)):

| What came in from the base | Verify and checks | Review |
|---|---|---|
| Only documentation, project memory or `.factory/` records | kept | kept |
| Code in files the task did not change (also dependencies, configuration, migrations or CI workflows) | repeated | kept |
| Code in files the task also changed | repeated | repeated, but only what came in: the reviewer gets those files and the diff since the reviewed commit |

`swfactory task update` and `swfactory task show` say it in `freshness` (`since`, `incoming`, `kind`,
`verify`, `review`, `reasons`: each reason is a file and why, for example `src/a.py: also changed
by this task`) and `task update` prints it as a warning. With opt-in
[`[verify] after_update = "ci"`](configuration.md#verify),
an unrelated update (`kind = "code"`) keeps passed `ci = true` checks valid (`"the PR's CI confirms"`),
while non-`ci` checks and any `overlap` update still re-run locally (`task show --full` `ci_owed`,
`task finish` and the PR body name what CI still owes). A conflict resolved by hand in code, or in a memory
document, counts as your change and makes the evidence and the review stale as any change of yours does.

The lead agent does this before verifying and before finishing. If the task is still behind at
`finish`, it finishes anyway with a warning.

## Reviews

After verifying, the agent re-reads its own diff and asks for the review, which delivers your
pending notes (a pause stops it) and moves the task to `in_review`. It does not start unless the
checks are proven for the current code and the manual evidence is current.

There is **one review**, of conformance and quality together. swfactory launches the reviewer agent you
chose (the previous attempt's, else the one chosen in ⚙ Config, else `[agents] reviewer`, else the lead's provider when none is
configured), with the `reviewer` model of that provider, in the task's workspace; `task launch` warns
when the reviewer differs from `[agents] reviewer`, and `task show` reports `review_agent` with
where the choice came from (`chosen`, `previous`, `machine`, `config` or `lead`) and why. It judges:

- **conformance**: every criterion and constraint is implemented and proven by its evidence, nothing
  is out of scope, and the design and decision records are respected;
- **quality**: correctness, failure paths, meaningful tests and maintainability;
- the repository's rules (`AGENTS.md`, `docs/conventions.md` and the rule files they point to), and
  that stored data, configuration and deployed clients keep working.

It reads the evidence of this commit instead of running the checks again, and never edits product
files. It delivers its verdict, findings (`blocker`, `major`, `minor`) and a line per criterion
directly to swfactory under its reserved review id. The review passes only when the reviewer says
`pass`, there are no `blocker` or `major` findings and every criterion is satisfied (a
change constraint that does not concern the task is marked `not_applicable`, with the reason). Otherwise the
agent fixes them, verifies again and reviews again. Each finding has a `kind`: `quality`,
`conformance` or `rule` (a repository rule was broken).

The lead never reads the reviewer's terminal: it waits with `swfactory task wait <task> [--review ID]
[--timeout SECONDS]` (up to 3600, default 300), which answers `pending` (run it again) or the verdict
with the finding counts and the blocker and major ones still open. A lead that ended its turn instead
and is idle is sent one note with the result and the next step; if no lead is running, the task's card
asks for you. The first `task review` can come
straight from `in_progress`. Whether a task is reviewed at all follows `[review] mode =
"auto" | "always" | "never"`, and `[review] instructions` lists repository files (a checklist,
security rules) that every review reads and applies; see [Configuration](configuration.md).

The repeated review is a **delta** (same design and base): it looks at the change since the last
one, at its open findings and at what the change could break, instead of the whole task again.
A review made stale only because the base brought in changes to files the task changed is also a delta: the
reviewer is given the incoming files and the diff since the reviewed commit. After three deltas in a row the next one covers the whole task, as does one after a binary file
changed or requested with `task review --whole`.
**After two failed rounds (the default of [`[review] max_failed_rounds`](configuration.md)) the task is blocked** (`review_not_converging`), the findings are kept,
and it is your call. `minor` findings don't block anything; they go in the PR description.

**Whole-change review on the last task.** When a change has two or more tasks and every other task
is already `done` (merged), the last task's review automatically covers the whole change as well as
its own diff — even when that task has `review: false` (unless `[review] mode = "never"`). The
first whole-change review is never a delta from an earlier task-only review (later re-reviews may
be deltas). The reviewer gets each earlier task's title and touched files to read at `HEAD`, all
change acceptance criteria and constraints, and checks cross-task behaviour (split clauses, failure
paths to the user, shared data writers, an end-to-end trace and operational files); any defect is
reported as an ordinary finding on this task. `task show --full` reports `review_integration` when
a review covers the whole change. If the last tasks run in parallel so none was reviewed after the
others were merged, `task finish` warns `no review covered the whole change`.

For how reviews are delivered and counted, see [Review internals](../internals/reviews.md).

## Memory

Before finishing, the agent asks itself what the project should remember:

| Question | Where it goes |
|---|---|
| Was a lasting decision made? | A new ADR in the decisions folder (`[docs.adr].dir`, default `docs/decisions/`), or one that supersedes an old one |
| Did you or a reviewer correct something that will come up again? | A working agreement, **only if you accept it** |
| Did a pitfall of the repo appear? | "Known pitfalls" in `docs/conventions.md` |
| Did the structure, a flow or an integration change? | `docs/architecture.md` |
| Did the visible product or its scope change? | `docs/product.md` |
| Did commands or critical rules change? | `AGENTS.md` |

These updates are committed **on the task branch**, so they reach you in the same PR as the code.
An accepted ADR is never rewritten. A changed decision gets a new ADR, and the old one only changes
its `Status` line to "superseded by NNNN".

## When a task is finished

`swfactory task finish` moves the task to `to_merge` only if all of these hold. Otherwise it lists
what is missing:

- every acceptance criterion is verified, and its evidence file is still there;
- the workspace has no uncommitted changes to tracked files (untracked files are only a warning:
  they are not part of the branch);
- the project checks passed, on the last commit and without uncommitted changes;
- the review, if the task needs one, passed on the last commit that changed code;
- memory was evaluated (even if the answer is "nothing to add");
- the change's approval is still valid.

Files changed outside the task's `scope` produce a warning, and the review decides if it is a
deviation.

Review findings that no later review marked as resolved (usually `minor` ones) are listed in
`open_findings`, with a warning each. The agent asks you, for each one, whether to fix it now, save it
as an idea or leave it.

## Publishing and merging

The task branch is on the remote from the start: claiming a task pushes it (so it shows on GitHub
right away). `task finish` publishes it: it pushes and opens the pull request (`published` in its
output; a failure warns and keeps the task finished, and `swfactory task publish <task>` retries).
Without an `origin` remote there is no pull request: you merge the branch into the base yourself.
A finished task without a pull request is published with `swfactory task publish <task>`.
Who merges the pull request depends on the mode ([Copilot and Autopilot](pilot.md)): the lead says it
in its last message.

`swfactory task publish <task> --wait-ci <minutes>` waits up to that long for the CI of the pushed
commit and reports it (`ci`, `next_step`); it never merges, and a failed or still running CI is not an
error: the PR is published. A repository without CI answers soon after GitHub's grace period for
checks to appear. If the PR is merged meanwhile, the task is recorded as merged.

A merge by swfactory (Autopilot, or `swfactory task merge <task>`) opens the PR if needed and merges it
with a merge commit, so the history and the evidence stay on GitHub. Merging is one task at a time per
repository, and what is merged is what was tested on top of the base as it is on the remote: when the
branch already contains `origin/<base>`, swfactory waits for CI before taking the repository's merge
turn (so other tasks with green CI can merge meanwhile). Once it takes the turn, if `origin/<base>` has
commits the branch lacks, swfactory merges them into the branch in its worktree (never a rebase, never a
forced push), pushes it, and waits for the CI of that new commit. It then merges the PR only if its head
is still that commit; if the base moved again meanwhile, it goes round again. With a failed or still
running check it does not merge, and the task stays `to_merge`. If the merge conflicts, the worktree is
left as it was and the files are listed: `swfactory task update <task>`, resolve, verify, publish again.
It also stops, saying why, if the worktree is missing, on another branch or has uncommitted changes. A PR
with no checks is merged right away only at the commit the task was finished on; otherwise the project
checks run in the worktree first and must pass. If GitHub refuses (conflicts, branch protection), the PR
stays open for you.
While a task is being published, merged or reworked, another `task rework` of it is refused (`publish_running`): wait for it to end.
A task that changed meanwhile anyway is not merged (`reason: task_changed`).
A base you merged yourself after `task finish` (by hand or with `task update`) is different: unless the last passed verify still covers it (that merge included, or nothing to repeat by the freshness rule above, `after_update` too), the merge runs `task verify` on that commit first and merges only if it passes (`reason: verify_failed` if not; `verify_needed` if the worktree is not clean at that commit). Only the base merges swfactory makes itself are left to the CI.
`swfactory task show <task> --full` and the board show the CI of a published task (`ci`) and, unless `[git] code_scanning` is `off`, its new code scanning alerts (`code_scanning`: open on the PR and not on the base, with rule, `path:line` and link, or `pending` until CodeQL has analysed the head commit). `task publish` and `swfactory status` list them too. With `code_scanning = "block"`, swfactory does not merge a PR that adds alerts (or is still `pending`) and says why; with `warn` (the default) it merges and warns. Alerts that cannot be read (no permission, code scanning not enabled) never stop the merge.
When GitHub Actions CI fails on a task's PR, the lead runs `swfactory task rework <task> --ci` and fixes it in its own session (`[git] ci_fix = "once"` by default; `"off"` disables it). In Autopilot, the engine only steps in when the lead is not working on it (waking an idle lead in its session or relaunching if it closed); a second failure waits for you.
The PR also gets a commit status, `swfactory/evidence`, that says what was proven ("5/5 criteria, checks
passed, reviewed"). It belongs to the commit the task was finished on: a commit pushed later does not
have it. It is not counted as CI, and it blocks nothing unless you require it in the branch's
protection rules. Quick changes get one too when their checks passed on what was committed.

Before merging a PR, the Factory checks whether anything arrived from the base since
the task's last passing review ([ADR 0002](../decisions/0002-one-freshness-rule.md)). Documentation,
Factory records and code in other files merge as usual; if code in files the task changed came in,
swfactory leaves the PR open, starts a delta
review of only what came in, and merges once that review passes on the final commit. Publishing an
already merged task again returns ok without merging twice.
The PR body opens with a plain-language summary (from `swfactory task finish --summary` or the
change's goal), followed by open findings if any (not confirmed as fixed), the criteria with
their status, the local checks, the reviews, the memory updates and any files changed outside the
task's `scope`. Publishing again pushes later commits to the same PR.
Without a usable `gh`, the branch is pushed and the PR (and the merge) is left to you.

When the task is merged it becomes `done` and its remote branch is deleted. With `git.cleanup = true`
(the default; `false` leaves them open), once the task has been quiet for 10 minutes, swfactory stops
its idle agents, closes their terminals, and removes its clean workspace and local branch (one task at
a time). It never removes a workspace with uncommitted files (keeping idle agents and terminals too, and
saying so), nor one where a busy agent (working, starting, asking, waiting, limited, error, or with an
open subagent) is still running (`workspace_in_use`: close or stop it first). Ignored files (`.env`,
`node_modules/`) are deleted with the workspace.

Removing a workspace runs the archive hook (`workspace.archive`, else the `orca.yaml` one: for example,
dropping a per-task test database), then `git worktree remove`. If the hook fails, the workspace is kept and `task cleanup` says why: fix the cause and run
`swfactory task cleanup <task>` again, or add `--ignore-hook-failure` to remove it anyway. Explicit
`swfactory task cleanup` retires idle agents as a step without waiting 10 minutes. With
`git.cleanup = true`, swfactory retries pending cleanups on `swfactory sync` and board refresh if a
workspace was kept, and keeps merge warnings on the task record to show once on its board card. If you
remove a worktree by hand (`git worktree remove`), the archive hook does not run.

## Quick changes: `/factory-quick`

For a fix, a rename or a small tweak that needs no design: `/factory-quick <what>` ("quick fix …",
or in Spanish "cambio rápido …"). `swfactory quick start` creates a worktree (`<repo>-worktrees/q-N-<slug>`,
or under `[workspace] root`) on a new branch `quick/<slug>` from the base branch — never switching the
main checkout's branch — runs the `[workspace] setup` hook there (a failure removes the worktree and fails
the start) and returns its `path` (`--idea I-N` retires a board idea and keeps its text if `quick drop`
drops it). The agent works in that worktree (`quick proof` for bug fixes; `quick check` which also suggests
a review when a sensitive category or many files are touched). If you ask for or accept a review, a
read-only reviewer checks the uncommitted changes (`git diff <base>` plus untracked files) before
committing. Then it commits, pushes, opens a pull request and records `quick finish` (before any merge;
`quick finish` refuses with `not_pushed` until the commit is pushed to `origin`);
`quick finish` and `quick drop` remove the worktree and local branch (refusing if the worktree has
uncommitted changes), so changes asked for later are a new quick change. The mode decides who merges it,
as for tasks ([Copilot and Autopilot](pilot.md)): in Copilot you do (or ask the agent to), in Autopilot the
agent does.
Open, published and the last 5 merged quick changes appear in the board header's **Quick changes** dropdown.
If the change turns out not to be small, it proposes `/factory-design`.

---

← [Previous: Designing a change](design.md) · [Back to the guide](../guide.md) ·
[Next: Following the work](status.md) →
