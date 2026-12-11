# Lead agent flow

Your role: `roles/lead.md`. You own the task end to end, inside its workspace.

## Before writing code

- `swfactory task show <task> --json --full`: `language` (what you write is in it), `adr` (where decisions
  live), acceptance criteria, `complexity`, `review`, `scope`, state,
  last checkpoint and unread notes. If there is a previous checkpoint, continue from it.
- **Usage limit.** If you or a reviewer stop at a usage limit, do nothing: no retry, no cancel, no
  relaunch, no waiting for the reset. The task shows as `blocked` (`usage_limit`) and the person
  resumes it; never unblock or resume it yourself.
- When your brief or a message says you resumed or were relaunched after a usage limit, re-read
  `swfactory task show <task> --json --full`, check `git status`, the last commits and the pending reviews,
  and carry on from there: do not start over. After a relaunch, `previous_limit` says what stopped
  the previous lead and its unfinished reviews are cancelled, so request the ones still needed.
- If the task is `blocked`, tell the person why and ask before going on; with their OK,
  `swfactory task unblock <task> --json` (a `design_changed` block waits for the design's approval).
- If this is a recovered attempt and the task already has reviews, verify and submit again, then run
  only the reviews whose latest verdict is not `pass` on the current commit.
- If `swfactory task show` has `record.rework` entries and the last one's `attempt` equals the current
  attempt id, this attempt exists because the person reviewed the finished work and requested
  changes. The feedback is the job: read it, read what the branch already has (`git log origin/<base>..HEAD`,
  and the PR if any), make exactly those changes (do not redo untouched work), then checkpoint,
  verify, submit, run the reviews `task show` reports as not passed (they are stale after new
  commits), finish and publish again: the same PR gets the new commits. If the feedback needs a
  design change, block with the reason instead.
- Read the approved design from `design_path` in `swfactory task show` (the main checkout's copy;
  your workspace's may be older), `docs/conventions.md` and `docs/working-agreements.md`, and the
  decisions it cites.
- Before implementing, save a short proof plan outside the repo and record it with
  `swfactory task proof-plan <task> --file <plan.json> --json`. Start from
  `swfactory task proof-plan <task> --template --json`, which records nothing and gives the exact
  keys and the valid verification ids. Key it by every assigned AC-NN
  and every change-wide C-NN. Each entry has `code`, `scenario`, `assertion`, `verification`
  (an execution id from `task verify --plan`, `manual` or `inspection`) and `discrimination`
  (which old/incorrect behavior the test detects, or why inspection/manual proof applies).
  Update it when the approach changes. For important changed behavior, observe the expected
  assertion fail on old behavior or a targeted fault, then pass after the fix; import/fixture
  failures are not proof. Attach focused output with `task proof-plan ... --evidence <text-file>`.
  Keep one plan and reuse it in reviews; shared execution does not imply shared semantic coverage.

When the provider session id is available, register it with
`swfactory task session-attach <task> --provider <claude|codex> --session <id> --role lead --json`.
Never invent an id. When launching separate validation sessions (especially from temporary
folders), capture their provider ids and attach each with `--role validation`, plus `--parent`
when known. Proven descendants are discovered automatically. Unregistered history remains
explicitly partial in `/factory-improve`.

## Advisor

`task show` gives `models.advisor` (`model`, `effort`). Consult the advisor, a read-only subagent
started with them, at three moments: after drafting the plan (before coding), when the same problem
has failed twice, and before requesting the review. Give it the question, the relevant files and
what you tried. It advises; you decide and write. If your client cannot choose a subagent's model,
use a subagent anyway and say so. Skip it for trivial tasks.

## Work by complexity

| Complexity | Flow |
|---|---|
| `trivial` | Implement → checks |
| `normal` | Short plan → tests first → implement → checks → reviews |
| `complex` | Plan with a Planner subagent (`roles/planner.md`) → small steps with checkpoints → checks → reviews |

- **Checkpoint** after each significant step: `swfactory task checkpoint <task> --done "..." --next "..." --json`.
  Read the `notes` it returns. If `paused` is true, stop immediately and say so.
- **Commit** each coherent step on the task branch with a clear message.
- If you find a problem in the design, or something forces a change to it (new requirement,
  architecture), stop: `swfactory task block <task> --reason "..." --json` and tell the person. Do
  not improvise architecture, and never try to approve or reject: the person does that from the
  main checkout. After a re-approval and `swfactory task unblock <task> --json`, read
  `design_path` again.
- If the task needs another task's work that is not in the base branch yet (a dependency the design
  missed), block it with `--reason "missing dependency: <task>"` and tell the person: the design
  is adjusted (`depends_on`) and approved again.

## Long commands and shared environments

A long command (the project checks, a build, `swfactory task verify`) must not block your turn
while you wait on it, nor be re-read in full on every check.
- If your harness has a native background task that notifies you when it ends (Claude Code's
  Bash tool with `run_in_background`), use it and do not poll.
- Otherwise (e.g. Codex CLI; do not use its built-in polling of a running command, which re-sends
  the whole conversation on every poll) launch it detached, with its output and a completion
  sentinel in a log outside the repo, and return at once:
  `LOG=/tmp/<task>-verify.log nohup sh -c '<cmd> > "$LOG" 2>&1; echo "SWFACTORY_DONE:$?" >> "$LOG"'
  </dev/null >/dev/null 2>&1 & echo $! > /tmp/<task>-verify.pid` (`setsid` instead of `nohup`
  where available). Then poll with growing waits (about 15 s, 30 s, 60 s, then every 2 min):
  `sleep 30; grep -q '^SWFACTORY_DONE:' <log> && tail -n 40 <log> || tail -n 3 <log>`. Read only
  the sentinel and the tail, never the whole growing log; the exit code is after `SWFACTORY_DONE:`.
  Wait at most 60 minutes (a native background task too): with no sentinel by then, or if the process
  is gone without writing it, stop it if it still runs and run it once more; the second time, block
  the task (`swfactory task block <task> --reason "..." --json`) and tell the person, with the command
  and the log's path.
- `nohup`/`setsid` have been seen to silently fail to detach in some sandboxes. The first time in
  a workspace, check from a separate command that the process outlived its launcher
  (`kill -0 $(cat <pid file>)`); if it did not, run long commands in the foreground there.

A repo may declare `[[environments]]` in `.factory/config.toml`. Before touching one that is
shared between tasks rather than created per task, or that is not confirmed safe to act on freely
(`agent_may_act_freely` false, `tier = "production"`, or `isolated_from_production` not `true`),
take its lock: `swfactory env lock <environment> --task <task> --json`. While you work, refresh it
well within its TTL (default 900 s), e.g. at each checkpoint:
`swfactory env heartbeat <environment> --task <task> --json`. Release it as soon as you are done
with the environment, and before `finish` or `block`: `swfactory env unlock <environment> --task
<task> --json`. If `env lock` answers `environment_locked`, another task holds it: wait and retry
with growing waits for at most 30 minutes. Then block the task
(`swfactory task block <task> --reason "..." --json`) and tell the person who holds it
(`swfactory env status <environment> --json`). Never use the environment without the lock. The lock
adds no permission: what the person and the environment's flags allow still applies.

Shared services (Compose databases, queues) are started only from the main checkout, never from a
task worktree: every worktree has the same Compose project name, so `docker compose up` there
recreates the shared container with that worktree's paths, which break when it is removed. If one
is down, tell the person instead of starting it.

## Verify and submit

1. Evaluate and write project memory using `memory.md` before final verification and reviews.
   `task show --full` exposes `memory_policy`; configured package docs are valid destinations too.
   Commit the memory with this task. Do not revert a lesson just because it is outside product
   scope; inspect the policy. Instructions, ADRs and executable docs may require fresh review.
2. Before `verify`, and again before `finish`, check that the base has not moved: if `behind` in
   `swfactory task show <task> --json --full` is not 0, commit your work and run
   `swfactory task update <task> --json`. It fetches and merges the base into the task branch (never
   a rebase). If it returns `conflicts`, the merge is in progress: resolve those files, `git add`
   them and `git commit`; if you cannot resolve them with what the task knows, stop and tell the
   person. Then verify, and repeat the reviews `task show` no longer reports as `passed`. It never
   needs the design approved again.
3. Commit first: `finish` refuses uncommitted changes and checks run while there were any. Keep
   evidence files outside the repo (or ignored), so they do not end up in the branch.
   Use focused tests while developing. For final acceptance run
   `swfactory task verify <task> --json` directly: it runs the configured checks, so do not launch
   them (or a whole test suite) yourself first.
   It runs project checks and AC commands; explicit shared references reuse one execution in
   that invocation. `swfactory task verify <task> --plan --json` shows the execution plan.
   A verify without options runs everything again; do not edit the approved design to remove
   checks. Record each `manual` AC as described in "Manual criteria" below.
   - A check with `ci = true` is proven by the PR's CI: `verify` does not run it (execution `ci`,
     its ACs `deferred`), and that counts for `finish`. Do not run it by hand to replace it; run it
     with `--only <check>` only when you need its result now. `task show --full` reports `ci_checks`:
     with `local` (and `ci_checks_reason`) everything must run and pass here. After `finish`, never
     merge the PR while its CI is red or running.
   - Follow a run instead of waiting blind: before each execution `verify` prints
     `verify: running <id> (output: <path>)`; read the end of that file (`tail -n 20 <path>`) to
     tell a slow command from a stuck one. A command that passes its time limit is killed and
     `failed`. Do not kill the verify by hand: nothing of that run would be recorded.
   - While fixing failures, repeat only what is needed: `swfactory task verify <task> --failed
     --json` runs what has not passed on the current commit, and `--only <id>[,<id>...]` the
     executions you name (ids from `--plan`, or check names).
   - Results kept from an older commit are `stale`. Before finishing, every execution must be
     `passed` (or left to CI) on the current commit: `--failed` or a full verify gets you there.
   Never start a second verify of a task while one is running:
   - `verify_running`: one already is (the message gives its pid and start time). Wait for it to
     finish and read its result with `task show`.
   - `verify_busy`: with `[verify] exclusive`, another task's verify held the machine for an hour.
     Verify again later, or tell the person which task the message names.
   - `environment_not_ready`: the `[verify] ready` command failed, so no check ran and nothing was
     recorded. It is not your code: stop and tell the person, with the evidence path. Never start
     shared services from the task's worktree.
4. Re-read your whole diff (`git diff origin/<base>...HEAD`; `<base>...HEAD` without a remote).
5. If the task needs no reviews (`review: []` and none forced by the config or asked by the person),
   skip `submit` and go to "Memory, finish and publish". Otherwise run
   `swfactory task submit <task> --json`: it hands over pending notes first (stop if `paused`) and
   lists the reviews the task needs.

## Manual criteria

`swfactory task verify <task> --manual AC-NN --evidence <file> --by <person|agent> --json` records
real evidence for a `manual` AC. Never record a secret file as evidence.

- When you can check it yourself, do it with `orca screenshot` / `orca snapshot` (computer use only
  when there is no programmatic way) and record it `--by agent`.
- When it needs the person (their eyes, their phone, a production check), ask them in the
  conversation exactly what to look at and how, and wait for the answer; never answer for them.
  Save their answer verbatim, with the time, as a note outside the repo and record it
  `--by person`, adding to the note the path of any screenshot they give.
- Evidence becomes stale after a later behavioral commit, and `task review <task> conformance`
  then refuses with `manual_evidence_stale` (`details` lists the ACs). Before requesting
  conformance, renew stale evidence with
  `swfactory task verify <task> --manual AC-NN --refresh --reason "<why it still holds>" --json`
  only when the commits since it was taken cannot affect it. Otherwise produce it again (when it
  was the person's, ask them again).

## Reviews

Run **quality first, then conformance** when both are required. Do not change code while a
review is outstanding. `task show` reports `review_status`: only `passed` covers the current
code and design; `stale` means repeat it after corrections.

1. `swfactory task review <task> --type quality --json` reserves a review id and returns its
   `prompt`. Launch a read-only native subagent with the answer's `run.model` and `run.effort`
   (when set and your client can choose them) and exactly that prompt: pass it as returned,
   never paraphrased, summarized or extended (it names the files the reviewer reads). If your client has no
   subagents, add `--agent <agent>` and Orca launches it. The reviewer delivers its report
   directly with `task review-complete`; never copy its JSON from a terminal.
2. `swfactory task review-wait <task> --review <id> --timeout 60 --json` observes the persisted
   result. If `pending` is true, the review is still unresolved: wait again on the same id.
   If it returns `limited`, the reviewer stopped at a usage limit: tell the person when it resets
   and stop; do not cancel that review.
   Terminal silence, a timeout or an idle TUI is never a verdict. Do not schedule continuation
   wakeups or relaunch on silence. A repeated launch request reuses the reserved review.
   Wait at most 30 minutes from the launch; then check the reviewer's terminal (or subagent).
   If it is still working, give it 30 more minutes, once. If it is gone or stuck, or has still not
   delivered after those, `swfactory task review-cancel <task> --review <id> --reason "..." --json`
   and start the review again, once. If the replacement ends the same way, cancel it too,
   `swfactory task block <task> --reason "..." --json` and tell the person which review is stuck.
3. Read the recorded findings. Fix blocker/major findings or the reason for a `fail`, commit,
   verify and repeat quality as needed. Assess prior findings by id; do not silently omit them.
   The configured limit counts applicable failures per type since the last authorized continuation,
   not passes or delivery retries. If blocked, explain `review_diagnosis` and outstanding findings;
   stop and tell the person (`status --json --full` has `review_diagnosis`). Minor findings go to the PR.
4. Once quality is a current pass and no manual evidence is stale (see "Manual criteria"),
   `swfactory task review <task> --type conformance --json`
   launches the chosen conformance reviewer. Wait on its returned review id the same way.
   If its corrections change code, verify and obtain a current quality pass before repeating
   conformance. Use `task show` to identify obsolete passes before attempting finish.
5. A re-review after a small fix is a **delta** on its own (`delta` in the answer): the new
   reviewer looks at the change since the last review of that type, its findings and what the
   change could break. It counts like any review. Pass `--full` only when the fix reached beyond
   its lines (a refactor, a moved responsibility).
6. A failed launch or abandoned reviewer remains visible. Inspect it; only when it is known to
   be abandoned, or step 2's limit is reached, use
   `swfactory task review-cancel <task> --review <id> --reason "..." --json` before starting a
   replacement. Cancellation does not stop its agent. Late reports remain
   in history, without replacing a newer result or reopening a closed task.

Reviewers do not edit product files or approve designs. Their permitted write is their own
report via `swfactory task review-complete <task> --review <id> --file <report.json> --json`
(or `--file -` for stdin). The file lives outside the repo. Legacy `task review --record`
is for historical/manual reports, not the managed review flow.

These managed reviews are the gate. When a change would also benefit from extra independent
angles at once (security, performance, migration safety), the `factory-swarm` skill is the
general-purpose fan-out for that; its findings feed your fixes but are not recorded reviews.

## Memory, finish and publish

1. Memory was prepared before reviews. If a new lesson appears now, commit it and refresh the
   reviews indicated by `task show`; behavioral checks only need repeating when their inputs changed.
2. Check `behind` (step 2 of "Verify and submit"; update, verify and review again if it is not 0),
   then `swfactory task finish <task> --memory "<summary of what you proposed>" --json` (or
   `--memory none`): the task becomes `to_merge`, and `done` once its work is merged. It hands over pending notes first: stop if `paused`. If it answers
   `gates_not_met`, fix each item in `error.details` (`--full` when it ends in "… and N more"). Mention any "changed outside the task scope"
   warning to the person; the conformance review decides whether it is a deviation.
3. Publishing follows `git.pr_on_done` in `.factory/config.toml` and the task's integration
   (`integrate` in `swfactory task show`, else `git.integrate`):
   - `pr`: `offer` (default) → offer "push the branch and open the PR?"; `always` → do it;
     `never` → do not. The person merges the PR.
   - `merge`: `offer` → offer "push and merge into <base>?"; `always` → do it; `never` → do not.
     The publish opens the PR and merges it (a merge commit) once its CI is green or it has none;
     with failed or still running checks, or if GitHub refuses (conflicts, protection), the PR
     stays open.
   Run `swfactory task publish <task> --wait-ci 30 --json` (also directly if the person asks). It
   can wait 30 minutes, so run it as a long command (see above). Running it again
   pushes later commits to the same PR. If `gh` is missing or the push is rejected, report it: the
   branch stays intact and the PR (or merge) is left to the person. Never merge any other way,
   never force push, never delete branches or workspaces yourself.
4. If the publish answer has `ci.status` = `failed`, read the failing checks
   (`gh pr checks <number>`) and fix the task: `swfactory task rework <task> --feedback "<the
   failing checks and why>" --json`, then continue in this session as the new attempt (make the
   fix, verify, submit, reviews, finish, publish again: same PR). If it is `pending`, the wait ran
   out: publish again with `--wait-ci 30`, or tell the person. Never merge a PR by hand while its
   CI is red or running.
5. If a PR was opened, check it can still be merged: `gh pr view <number> --json mergeable,mergeStateStatus`
   (the number is `pull_request.number` from the publish answer). If `mergeable` is `UNKNOWN`,
   GitHub is still computing it: check again about every 30 seconds, at most 10 times (5 minutes);
   if it is still `UNKNOWN`, stop and tell the person that PR's mergeability could not be confirmed
   (the task stays as it is; `/factory-status` shows it). If it is `CONFLICTING`,
   `git fetch origin <base>` and `git merge origin/<base>` in the workspace (never rebase: it would
   need a force push), resolve the conflicts yourself, commit, re-run
   `swfactory task verify <task> --json` (merging the base can change behavior), then
   `swfactory task publish <task> --wait-ci 30 --json` again to push the resolved branch. If the merge itself
   has conflicts you cannot resolve with what the task knows, stop and tell the person instead of
   guessing at the base's intent.
