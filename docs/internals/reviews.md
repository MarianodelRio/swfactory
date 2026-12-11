# Review internals

How managed reviews are delivered, how failures are counted and continued, and what the prompts
ask of agents when correcting defects. For contributors and advanced users; the user-facing view is
in [Building a task § Reviews](../guide/build.md#reviews).

## Durable review delivery

Every review has a `review_id`, a fixed target commit and a design digest. Run quality first,
then conformance. `task review --type quality` returns a prompt for the native subagent; add
`--agent` to launch in Orca. The first review of an `in_progress` task also delivers the pending
person notes (a pause note blocks the task instead and reserves nothing) and moves it to
`in_review`. No review starts unless the task's checks are proven for the current code, by the
same rule `finish` uses (`verify_needed`).

Reviewers deliver their own JSON with
`task review-complete <task> --review <id> --file <report.json>` (`--file -` reads stdin).
The lead uses `task wait <task>`, without terminal scraping or scheduled wakeups. It takes the
newest unfinished review (`--review` names another), waits up to `--timeout` seconds (300 by
default, at most 600) and answers `{pending: true}` while there is no result; then `verdict`,
`round`, the `findings` count and `open`, the unresolved blocker and major findings of that type
(`--full` returns the run and the whole report). A reviewer stopped at a usage limit is answered
as `limited`. Use `task review-cancel` with a reason to abandon a launch explicitly; it does not
terminate the agent. Late results remain in history. `task show`, status and the board expose
`review_status`, including stale passes. Finish uses that same freshness check. A review of a
branch that changes nothing against its base is refused (`review_empty_diff`);
`--allow-empty-diff` reserves it anyway, records `empty_diff: true` on the run and asks the reviewer
to check the tree at the target commit against the requirements.

A run does not carry the design. At reservation, the approved `design.md` is written (secrets masked)
once per design digest to `.factory/state/evidence/<task>/design-<first 12 hex digits>.md`; the run
records that path, relative to `.factory/state/`, as `design_snapshot`, and `design_digest` binds the
run, the snapshot and the approval. The prompt names the file by absolute path. A prompt still over
24 KB is written next to it as `review-<run id>.md`, and a short prompt pointing there is returned
and launched. Runs reserved by earlier versions keep their `design_text`, which nothing reads; one
reused while still reserved gets its snapshot then.
Old reports imported without a run stay in the record. A bare conformance pass cannot satisfy the
coverage contract: existing reservations retain their delivery format, but old conformance passes
need a new covered review before closing. New reports declare their version in the reserved request.

## Delta runs

A review that is stale only because of a small new change does not start over. `task review` makes a
delta run when all of this holds for the latest completed run of the same type and its report:

- the report applies (it is not historical) and the run was not an `empty_diff` one;
- the design digest is the same, and so are the verification plan, the policy and, for conformance,
  the project memory;
- the base commit is the same (merging the base in between, as `task update` does, means a full
  review, since the diff would carry other work);
- its commit is an ancestor of `HEAD`, which differs from it by at most 200 added plus removed
  lines (a binary file counts none);
- fewer than 2 delta runs of that type in a row since the last full one.

Otherwise the review is full; `--full` forces that (with a delta still reserved, cancel it first).
A delta run records `delta: {from_run, from_commit, lines}`, also in the `task review --json`
answer. Its prompt asks to review `git diff <from_commit> <commit>`, with the whole task diff as
context, to assess the previous findings and, for conformance, to start from the previous coverage.
The report, its validation and the gates are those of a full review: a passed delta run covers the
current commit.

## Review failures and continuation

Reports retain lifetime round numbers separately from the failure allowance. Applicable failures
count per type within a continuation period; passes, delivery retries, historical reports,
cancelled requests and launch errors do not spend it. `max_failed_rounds` wins over the old
`max_rounds` alias; the alias now has these same failure-counting semantics. New init configs use
the explicit name. An authorized `task unblock` after a review-limit block starts a new period,
preserving reports and findings. Older-period results remain historical.

New findings receive stable ids. The next reviewer sees `previous_findings` in the request and
returns `finding_status`, mapping each outstanding major/blocker id to `status` (`resolved`,
`unresolved`, `partial`, `disputed`) and an evidence-backed `reason`. Assess old findings rather
than introducing them under new ids. A pass requires prior major/blocker findings to be resolved.

Failed version-2 reviews also include `diagnosis` with `cause`, `explanation` and `evidence`
(a list of references). Causes are `omitted_requirement`, `incomplete_fix`, `regression`,
`insufficient_evidence`, `unclear_contract`, `review_workflow` or `undetermined`. A causal claim
requires evidence; use `undetermined` and explain the missing information otherwise. Discovery
time alone does not establish introduction time or model incapacity. Task views and the board
show the diagnosis; `/factory-improve` distinguishes applicable failures and historical results.

## Related cases when correcting defects

The lead, planner and quality-reviewer prompts ask agents to consider the underlying guarantee,
related operations, boundaries and failure/retry paths when correcting a defect. This is a
prompt-level mitigation only: swfactory does not enforce completeness of these investigations or
guarantee that every related case was tested. The CLI checks described in
[Requirements and conformance](verification.md#requirements-and-conformance) enforce
report structure, coverage and freshness; they cannot establish the completeness of an agent's
reasoning.

---

[Back to internals](index.md) · [Next: Verification internals](verification.md) →
