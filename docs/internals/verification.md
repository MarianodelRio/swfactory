# Verification internals

Conformance coverage, shared verification evidence, and how memory paths affect
check and review freshness. For contributors and advanced users; the user-facing view is in
[Building a task § Verification and evidence](../guide/build.md#verification-and-evidence).

## Requirements and conformance

Before coding, the lead names for each AC the test that would fail on the old behavior and writes it
first. Nothing records it: the evidence is what `task verify` runs and the reviewers read.

Manual evidence is attached to a commit: after behavioral changes, repeat the observation. Old
manual evidence without commit metadata must be attached again before closing.

Binding obligations should be explicit ACs. Optional `## Constraints` bullets such as
`- C-01: Expose exactly the six public actions listed above.` apply to every task in the change
(a review marks one `not_applicable` when a task's change cannot meet or break it).
Task-specific obligations belong in its ACs. The design critic checks for binding requirements
hidden only in explanatory prose. All design changes still require explicit reapproval.

Review runs record the approved design's digest and a `design_snapshot` path (the design is stored
once per digest, see [Reviews](reviews.md)), the requirement list, the verification-definition digest
and evidence references. Execution ids are `check:<name>`, `verification:<name>` or `ac:AC-NN`.
Reviewers use these reserved sources, and their report carries:

```json
{
  "coverage": {
    "AC-01": {
      "status": "satisfied",
      "evidence": ["evidence/CHG-1.1/<run>/execution-1.txt"],
      "note": "test_manifest_changed asserts Core was not called"
    }
  }
}
```

Coverage must contain exactly every reserved obligation. Status is `satisfied`, `violated` or
`unverified`, or, for a constraint only, `not_applicable`: it does not concern this task (it belongs
to another one), the `note` says why, `evidence` may be empty and a pass allows it. Each satisfied AC cites its bound, passing acceptance evidence; shared evidence is
allowed but its assertions must establish each claim. A constraint assessed through code inspection
can cite the reserved `git:<target sha>` reference. A violated obligation fails the review, and a
pass cannot leave one unverified. Changed definitions or policy invalidate the review; missing
reserved evidence also prevents a current pass. swfactory enforces report completeness, not the
truth of the reviewer's technical reasoning.

## Sharing verification evidence

Acceptance entries still accept command strings and `manual`. They also accept
`{check: test}` to share the configured `[checks].test` execution, or `{verification: behavior}`
to share a command defined in the task's optional `verification` map:

```yaml
verification:
  behavior: "pytest tests/test_behavior.py"
acceptance:
  AC-01: {verification: behavior}
  AC-02: {verification: behavior}
  AC-03: {check: test}
```

Each explicit shared verification runs once and its evidence is linked to all referencing
criteria. Failures and missing programs propagate to all of them. Separate literal commands
remain independent, even with identical text; design validation warns about duplicates.
Finish rejects evidence if the resolved commands/bindings
changed, or code changed during verification. Shared evidence must still prove each criterion.
During development use focused tests; for final acceptance run `swfactory task verify`, which reuses what is already proven
for the code as it is (`--force` runs everything again).
Reviewers inspect recorded evidence and repeat tests when investigating a concrete gap.

## Reusing proven executions

A plain `task verify` reuses an execution when its stored result is `passed` and not `dirty`, the
stored plan and policy digests still match, its evidence file exists, and its commit is on the
branch and contains the last behavioral commit (`git.last_code_commit`), the same rule `finish`
applies. Nothing is reused while behavioral files are edited and not committed. A `ci` deferral is
reused while the task is still in `defer` mode. `[verify] ready` runs only when something has to.

## Memory paths and final review order

Prepare and commit memory before final verification and the review. Configure
package prose destinations and behavioral documentation explicitly, for example:

```toml
[memory]
paths = ["docs/*.md", "docs/**/*.md", "harness/docs/*.md"]
behavior_paths = ["harness/docs/executable-guide.md"]
```

`paths` replaces the default prose destinations. Only `.md`, `.rst` and `.txt` files qualify as
memory; scripts and schemas remain behavioral even inside a documentation directory. Allowed
memory is exempt from product scope warnings. Ordinary prose does not invalidate behavioral
checks, but a change after the review needs a new one (a delta). `behavior_paths`
overrides the prose exemption for check freshness. Root instruction files remain behavioral.
The approved design and resolved verification commands have separate freshness checks. Changing
the memory policy itself invalidates verification and new managed reviews.

If a lesson arises after reviews, commit it and inspect `task show` for which reviews became
stale. Evidence stays valid while its inputs do, so a new `verify` runs only what lost it.

---

← [Previous: Review internals](reviews.md) · [Back to internals](index.md) ·
[Next: Measurement internals](measurement.md) →
