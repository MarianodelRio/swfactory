# Review internals

How managed reviews are delivered, how failures are counted and continued, and what the prompts
ask of agents when correcting defects. For contributors and advanced users; the user-facing view is
in [Building a task § Reviews](../guide/build.md#reviews).

## Durable review delivery

New reviews have a `review_id`, a fixed target commit and a design digest. Run quality first,
then conformance. `task review --type quality` returns a prompt for the native subagent; add
`--agent` to launch in Orca. Reviewers deliver their own JSON with
`task review-complete <task> --review <id> --file <report.json>` (`--file -` reads stdin).
The lead uses `task review-wait <task> --review <id> --timeout 60`, without terminal scraping
or scheduled wakeups. A timeout is still pending. Use `task review-cancel` with a reason to
abandon a launch explicitly; it does not terminate the agent. Late results remain in history.
`task show`, status and the board expose `review_status`, including stale passes. Finish uses
that same freshness check. A review of a branch that changes nothing against its base is refused (`review_empty_diff`);
`--allow-empty-diff` reserves it anyway, records `empty_diff: true` on the run and asks the reviewer
to check the tree at the target commit against the requirements.

A run does not carry the design. At reservation, the approved `design.md` is written (secrets masked)
once per design digest to `.factory/state/evidence/<task>/design-<first 12 hex digits>.md`; the run
records that path, relative to `.factory/state/`, as `design_snapshot`, and `design_digest` binds the
run, the snapshot and the approval. The prompt names the file by absolute path. A prompt still over
24 KB is written next to it as `review-<run id>.md`, and a short prompt pointing there is returned
and launched. Runs reserved by earlier versions keep their `design_text`, which nothing reads; one
reused while still reserved gets its snapshot then.
Existing `task review --record` remains for historical/manual reports.
Imports cannot replace managed results. A bare conformance pass cannot satisfy the new coverage
contract. Existing reservations retain their delivery format, but old conformance passes need a
new covered review before closing. New reports declare their version in the reserved request.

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
[Requirement proof and conformance](verification.md#requirement-proof-and-conformance) enforce
report structure, coverage and freshness; they cannot establish the completeness of an agent's
reasoning.

---

[Back to internals](index.md) · [Next: Verification internals](verification.md) →
