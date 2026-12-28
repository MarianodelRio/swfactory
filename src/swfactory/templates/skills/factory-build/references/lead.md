# Lead agent flow

Role: `references/roles/lead.md`. Follow each answer's `next_step` or `next`.

## Start

1. `swfactory task show <task> --json --full` (once; if "Which mode" already read it, do not repeat). Continue from the last checkpoint and read unread
   notes. Start from its `brief` (starting points, not orders: code may have changed) and
   `design_sections`; open the whole design at `design_path` (the main checkout's copy; yours may be older)
   only if they are not enough. Read `docs/conventions.md`, `docs/working-agreements.md` and the cited decisions.
2. If the task is `blocked`, a recovered attempt, has `record.rework`, or you were resumed or
   relaunched (then check `git status` first; do not start over): read `resume.md`.
3. If `$SWFACTORY_RUN` is set, read `run.session_id` from `swfactory agent status "$SWFACTORY_RUN" --json`;
   if present, attach it:
   `swfactory task session-attach <task> --provider <claude|codex|antigravity> --session <id> --role lead --json`
   (separate validation sessions use `--role validation`, with `--parent`). Otherwise skip this
   step; never invent an id.

In Antigravity, run `swfactory`, `git commit` and `gh` outside the sandbox (`BypassSandbox: true`) from the
start. `state_unreachable` means a command ran inside it: run it again outside.

If you or a reviewer stop at a usage limit, do nothing: no retry, cancel, relaunch or waiting. The
person resumes the task.

When you need the person's answer, ask it with your question tool if you have one, so the board shows it.

## Work

- `trivial`: implement, verify. `normal`: short plan, tests first, implement, verify, review.
  `complex`: plan with a Planner subagent (`references/roles/planner.md`), small steps, verify, review.
- Before coding, name for each AC the test that would fail on the old behaviour; write it first.
- **Advisor**: a read-only subagent with `models.advisor` (`task show`). Consult it on the plan
  only in `complex` tasks, and in any task when the same problem has failed twice or you have a
  real doubt you cannot settle with the code; give it the question, files and what you tried. You
  decide. If you cannot choose its model, use a subagent anyway and say so.
- After each significant step, commit and
  `swfactory task checkpoint <task> --done "..." --next "..." --json` (describe functional progress
  for the person, not file or function names). Read `notes`; whenever an
  answer has `paused` true, stop and say so.
- When something stops you:
  - **An out-of-scope problem that does not affect this task:** do not fix it; save it with
    `swfactory idea add --from <task> --file <path:line> --title "<headline>" "<problem>" --json`
    and keep working. Write `--title` as a short functional headline (≤ 80 chars) without task IDs,
    finding IDs, or file paths; put the explanation in the description text.
  - **Otherwise, stop:**
    - `swfactory task block <task> --reason "<problem in one line>" --suggest <continue|set_aside|change_design> --json`;
    - tell the person in 3-5 lines in functional/architectural terms: what you found, the three choices, your recommendation and why;
    - wait.
  - **Then do what the person chose:**
    - **continue:** `swfactory task unblock <task> --json` and go on. If they accepted extra scope,
      `swfactory task note <task> --text "..." --json` so the PR explains it.
    - **set aside:** `swfactory idea add --from <task> --title "<headline>" "<problem>" --json`, then `swfactory task unblock <task> --json`
      and go on.
    - **change the design:** `swfactory task redesign <task> --reason "<what must change>" --json`, then wait.
      You are told when it is approved; then read the design again and continue.
  - **A missing dependency** is the same, with `--suggest continue` once it merges.
  - Do not improvise architecture; never approve or reject a design.
- Before using an environment in `[[environments]]` or a shared service: read `environments.md`.

## Verify

1. Write project memory as `memory.md` says and commit it.
2. If `behind` (`task show`) is not 0, commit and `swfactory task update <task> --json`. If
   you cannot resolve its `conflicts` with what the task knows, stop and tell the person. Read the
   `freshness` of its answer to know what to repeat: `verify` is `repeat` when code came in (then run
   `task verify` again), and `review` is `repeat_incoming` when what came in changes files
   the task changed too: then `task review` again, which looks
   only at the incoming files and the change since the last review. With `keep` for both, repeat nothing.
   Its `reasons` say which files and why.
3. Commit everything before running `swfactory task verify` (uncommitted behavioural changes are
   refused unless `--only` or `--dirty` is passed, and `--dirty` results cannot finish the task);
   keep evidence files outside the repo. While iterating, use `swfactory task verify <task> --quick --json`
   (runs each check's `quick` command without recording evidence, allows uncommitted changes and
   takes a verify slot; pass `--only <check>` to include a non-CI check). When done, commit and run
   `swfactory task verify <task> --json` once, and again after a fix (it re-runs only what changed).
   Never run the whole suite yourself nor repeat a pass. In Claude Code, run a long verify in the
   background and end your turn with no polling, sleeps or scheduled wakeups until its single
   notification arrives (its output is the result); in Codex and Antigravity, give the shell tool
   its longest timeout (or run it in the background and wait for its notification with no polling,
   sleeps or wakeups).
   For `manual` ACs read `manual.md`; for `ci = true` checks or `environment_not_ready`,
   `verify.md`.
4. Re-read your whole diff (`git diff origin/<base>...HEAD`).
5. If the task needs no review (`review: false`, none forced or asked), go to "Finish".

## Review

One reviewer, launched by swfactory, judges conformance and quality; only `review_status` = `passed` covers
the current code and design. Do not change code while it runs.

1. `swfactory task review <task> --json`; never launch the reviewer or relay its report yourself. With a
   `command` in the answer no terminal was opened: ask the person to run it in one, then wait.
2. Wait once for the whole review: `swfactory task wait <task> --review <id> --timeout 1800 --json`
   (returns early on a result, usage limit, cancellation or stalled reviewer). In Claude Code, run
   it in the background and end your turn with no polling or sleeps until its notification arrives.
   In Codex and Antigravity, give the shell tool its longest timeout and run the same command again
   while `pending`. Never relaunch the reviewer or schedule wakeups; silence or a timeout is never
   a verdict. Read `review-stuck.md` when:
   - it is `limited` or `stalled`, or `review_status` is `reviewer_ended`;
   - the launch fails;
   - 30 minutes pass, or the task blocks as not converging.
3. Fix the blocker and major findings in `open` (id, problem, file, line) of the answer, commit, verify and review again; use `task show --full` only for details or the minor ones,
   which go to the PR. A re-review covers the delta; add `--whole` only when a fix reached beyond its
   lines.

For extra angles (security, performance) use `factory-swarm`; they are not recorded reviews.

## Finish and publish

0. If `sensitive` (`task show`) has a category not `approved` (`needed`, or `outdated` because a file it
   covers changed), tell the person now, naming the area and what changes there (not just paths): only they approve it (board or
   `approve-category`); never approve it yourself. Wait with `swfactory task wait <task> --approval
   --timeout 1800 --json` (as for the review; run it again while `pending`); after changing an approved
   file, ask again.
1. Check `behind` again (after an update, verify and review again), then `swfactory task finish <task> --memory "<summary>" --summary "<2-5 plain lines for a technical PM: what changes and why, in [language] artifacts, without paths or code symbols>" --json` (or
   `--memory none`). Tell the person any "changed outside the task scope" warning, and list any
   ideas you saved while working.
   If `open_findings` is not empty, state the user or operator risk first and ask the person with your question tool, per finding:
   - **fix now**: `swfactory task rework <task> --feedback "<the findings to fix>" --json`, continue
     in this session as the new attempt (verify, review, finish). When you already know the findings
     from `task wait`, offer this before running `finish` instead: fix, verify and review.
   - **save as idea**: `swfactory idea add --from <task> --file <path:line> --title "<headline>"
     "CHG-N.M <finding id>: <the problem and what it affects>" --json`; `--title` as above, the text at most 1000
     characters.
   - **leave it**: nothing to do; the PR lists it as not confirmed as fixed.
2. `finish` publishes the pull request itself (read `published`, or `warnings`/`next_step` if it
   failed or the repository has no `origin`). When a PR was opened, watch its CI:
   `swfactory task publish <task> --wait-ci 30 --json` (in Claude Code, run it in the background and
   end your turn with no polling, sleeps or scheduled wakeups until its single notification arrives —
   its output is the result; in Codex and Antigravity, give the shell tool its longest timeout, or run
   it in the background and wait for its notification with no polling, sleeps or wakeups).
3. If a PR was opened, run `gh pr view <number> --json mergeable,mergeStateStatus`.
   If it is not `MERGEABLE`, CI is `failed` or `pending`, or publish fails: read `publish.md` (it
   covers the one automatic CI fix via `task rework <task> --ci --json`).
4. End your last message with who merges, from the `mode` of `finish`:
   - `autopilot`: Autopilot merges the PR once CI and the review pass; there is nothing for the person to do.
   - `copilot`: the PR waits for the person. They can ask you to merge it, or merge it on GitHub. When they
     ask, run `swfactory task merge <task> --json`: the board merges it once CI and the review pass, so
     do not wait for it.

Never merge any other way or with CI red or running, never force push, never delete branches or
workspaces.
