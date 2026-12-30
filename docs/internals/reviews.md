# Review internals

How managed reviews are delivered, how failures are counted and continued, and what the prompts
ask of agents when correcting defects. For contributors and advanced users; the user-facing view is
in [Building a task § Reviews](../guide/build.md#reviews).

## Durable review delivery

Every review has a `review_id`, a fixed target commit and a design digest. `task review` reserves it
and launches an agent of the task's reviewer provider (`--agent` picks another), with that
provider's reviewer model. The first review of an `in_progress` task also delivers the pending
person notes (a pause note blocks the task instead and reserves nothing) and moves it to
`in_review`. No review starts unless the task's checks are proven for the current code, by the
same rule `finish` uses (`verify_needed`), and the manual evidence is current
(`manual_evidence_stale`).

Reviewers deliver their own JSON with
`task review-complete <task> --review <id> --file <report.json>` (`--file -` reads stdin).
The lead uses `task wait <task>`, without terminal scraping or scheduled wakeups. It takes the
newest unfinished review (`--review` names another), waits up to `--timeout` seconds (300 by
default, at most 3600) and answers `{pending: true}` while there is no result; then `verdict`,
`round`, the `findings` count and `open`, the unresolved blocker and major findings
(`--full` returns the run and the whole report). A reviewer stopped at a usage limit is answered
as `limited`. Use `task review-cancel` with a reason to abandon a launch explicitly; it closes the
reviewer's agent through its launcher (never a lead). Late results remain in history.

The prompt gives the reviewer a fixed file for its report, `<state>/antigravity/reports/<review id>.json`
(one folder for every provider: it is the one folder an Antigravity sandbox can write besides its
workspace; created at launch). The reviewer writes it and runs `review-complete` with it; when that
fails (in a sandbox it answers `state_unreachable`) it just ends its turn. The reviewer's launcher
(`swfactory agent run`, outside the sandbox) looks about once a second: once the agent has been idle for
a few seconds (`SWFACTORY_DELIVERY_GRACE`, default 5) and the review is still open, `reviews.deliver`
reads the file and completes the review through the same `complete()` as the reviewer would. A file that
is missing or refused is not an error of the launcher: why is kept in the review run (`delivery`), and
the file is read again only if it changes (the agent may be spoken to and go idle later). A review that
is completed or cancelled is never recorded again. When a review is completed, the launcher stops its
agent once it is `idle` past the grace (or after 60 s if still working, or at once if it has ended) and
ends without waiting for Enter.

`task wait` returns early, with `pending: false`, a `stalled` reason and a `next_step` that cancels the
review and requests another, when the reviewer's agent has been idle or ended for 45 s without a valid
report (it delivers a valid saved file first). An agent that waits for a permission is not stalled:
`pending` stays true and `waiting_for_person` says so. `review_status` is then `reviewer_ended`, which
`task show`, `status` and the board show as "the reviewer ended without a result"; no task state is
added. A mistyped `--review` answers `review_not_found` with the open review's id in `next`. `task show`, status and the board expose
`review_status`, including stale passes. Finish uses that same freshness check: a pass goes stale
with a later code or project memory commit (what only came in from the base by a merge does not count, unless
a conflict was resolved by hand), or when the design, the task, its checks or the memory
policy change. A review of a branch that changes nothing against its base is refused
(`review_empty_diff`); `--allow-empty-diff` reserves it anyway, records `empty_diff: true` on the
run and asks the reviewer to check the tree at the target commit against the requirements.

## The prompt

`app/review/prompt.py` builds the prompt from the [reviewer role](../../src/swfactory/templates/roles/reviewer.md)
and the [reviewer prompt template](../../src/swfactory/templates/prompts/reviewer.md), adding what the
reviewer cannot get cheaply: the task, commit and base; the path of the design snapshot; the
`git diff --stat` (without lockfiles and files marked `linguist-generated`) and `git log --oneline`
of the change, with the command to read hunks file by file; each requirement with its status and
evidence path; the open findings of earlier reviews; any repository `[review] instructions` files; the
person-language note (`spawn.person_language_note`); for Antigravity reviewers, a note to run
`swfactory` commands with `BypassSandbox: true`, read diffs one file at a time (since `agy` cuts
long command output), and search with its search tool or `grep` (`rg` may not be installed); and the
report command and schema. It is a few
kilobytes. Over 24 KB (`runs.PROMPT_LIMIT`) the launcher writes it to `runs/<run id>.prompt.md` and passes
a short pointer instead (`store/runs.py` `deliverable_prompt`).

At reservation, the approved `design.md` is written (secrets masked) once per design digest to
`.factory/state/evidence/<task>/design-<first 12 hex digits>.md`; the run records that path,
relative to `.factory/state/`, as `design_snapshot`.

## The report

```json
{"commit": "<sha>", "verdict": "pass|fail",
 "findings": [{"severity": "blocker|major|minor", "kind": "quality|conformance|rule",
               "problem": "...", "file": "...", "line": 1, "fix": "..."}],
 "coverage": {"AC-01": {"status": "satisfied|violated|unverified|not_applicable", "evidence": ["..."], "note": "..."}},
 "finding_status": {"<earlier id>": {"status": "resolved|unresolved|partial|disputed", "reason": "..."}},
 "diagnosis": "optional, why it failed"}
```

`finding_status` and `diagnosis` are optional; a finding may bring its own `id`. A blocker or major
finding, or a violated requirement, makes the verdict `fail`. See
[Requirements and conformance](verification.md#requirements-and-conformance) for coverage.

## Delta runs

A review that is stale does not start over. `task review` makes a delta run when all of this holds
for the latest completed run and its report:

- the report applies (it is not historical) and the run was not an `empty_diff` one;
- the design digest and the base commit are the same (merging the base in between, as `task update`
  does, means the whole diff, since the delta would carry other work);
- its commit is an ancestor of `HEAD` and differs from it;
- no binary file changed since;
- fewer than 3 delta runs in a row since the last whole one.

Otherwise the review covers the whole task diff; `--whole` forces that (with a delta still reserved,
cancel it first). A delta run records `delta: {from_run, from_commit}`, also in the
`task review --json` answer. Its prompt shows the change since `from_commit` and the open findings. The report, its validation and the gates are
the same: a passed delta run covers the current commit.

## Whole-change (integration) reviews

When a change has two or more tasks and every other task is `done` (merged), `task review` on the
last task records `integration: true` on the run and adds a whole-change block to the prompt (normal
prompts stay unchanged and under 4 KB). The block lists each earlier task's title and the files its
recorded `commits` touched (falling back to `scope`) to read at `HEAD`, the change's other
acceptance criteria, and cross-task checks (split clauses, failure paths to the user, shared data
writers, one end-to-end trace and operational files). Report validation and `coverage` are
unchanged: whole-change defects are ordinary findings.

The first integration review is never a delta of a non-integration review; a later re-review of an
integration review may be a delta. A last task with `review: false` still requires a review unless
`[review] mode = "never"`. `task show --full` exposes `review_integration`. When parallel last tasks
finish with every other task in `to_merge` or `done` and no integration review covered the change,
`task finish` warns `no review covered the whole change`.

## Reviews recorded by 3.x

3.x had two review types, `quality` and `conformance`. Their runs and reports stay in the record and
are shown as history, but do not satisfy the review: a task in flight at the upgrade needs one new
review. A run of theirs still unfinished cannot deliver anymore; cancel it.

## Review failures and continuation

Reports retain lifetime round numbers separately from the failure allowance. Applicable failures
count within a continuation period; passes, delivery retries, historical reports,
cancelled requests and launch errors do not spend it. `max_failed_rounds` is the key; `max_rounds`
is the older name, read only when it is absent, and counts failures the same way. New init configs
use `max_failed_rounds`. An authorized `task unblock` after a review-limit block starts a new period,
preserving reports and findings. Older-period results remain historical.

New findings receive stable ids. The next reviewer sees the open findings (`previous_findings`) in its
prompt and returns `finding_status`, mapping each outstanding major/blocker id to `status` (`resolved`,
`unresolved`, `partial`, `disputed`) and an evidence-backed `reason`. Assess old findings rather
than introducing them under new ids. A pass requires prior major/blocker findings to be resolved.

`diagnosis` is free text. It may also be an object with `explanation` and `cause` (default
`undetermined`); causes are `omitted_requirement`, `incomplete_fix`, `regression`,
`insufficient_evidence`, `unclear_contract`, `review_workflow` or `undetermined`. Discovery
time alone does not establish introduction time or model incapacity. Task views and the board
show the diagnosis; `/factory-improve` distinguishes applicable failures and historical results.

## Related cases when correcting defects

The lead and planner prompts ask agents to consider the underlying guarantee,
related operations, boundaries and failure/retry paths when correcting a defect. This is a
prompt-level mitigation only: swfactory does not enforce completeness of these investigations or
guarantee that every related case was tested. The CLI checks described in
[Requirements and conformance](verification.md#requirements-and-conformance) enforce
report structure, coverage and freshness; they cannot establish the completeness of an agent's
reasoning.

---

[Back to internals](index.md) · [Next: Verification internals](verification.md) →
