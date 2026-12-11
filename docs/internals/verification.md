# Verification internals

Proof plans and conformance coverage, shared verification evidence, and how memory paths affect
check and review freshness. For contributors and advanced users; the user-facing view is in
[Building a task § Verification and evidence](../guide/build.md#verification-and-evidence).

## Requirement proof and conformance

Before implementing, record a compact proof plan with
`swfactory task proof-plan CHG-1.1 --file /tmp/proof.json --json`. It is keyed by the task's ACs
and any change-wide constraints, each identifying code, scenario, expected assertion, verification
execution and the incorrect behavior it distinguishes. For example:

```json
{
  "AC-01": {
    "code": "harness/execute.py:run",
    "scenario": "the manifest changes after preview and before execution",
    "assertion": "execution refuses and Core is not invoked",
    "verification": "verification:execution_guard",
    "discrimination": "a preview-only guard lets this execution through"
  }
}
```

`task proof-plan <task> --template --json` prints an empty plan keyed by exactly the required ids,
with the valid verification ids, and records nothing.

Execution ids are `check:<name>`, `verification:<name>` or `ac:AC-NN`.
Use `manual` or `inspection` when appropriate. Re-record the plan when its approach or definitions
change. Add `--evidence /tmp/focused-test.txt` to attach UTF-8 output showing an important test's
expected failure on old behavior or a targeted fault, and success after correction. swfactory masks
secrets and preserves this evidence. A broken import or fixture is not proof of the requirement.
Use this same plan in reviews; no extra full-suite execution is implied.

Newly claimed nontrivial tasks require a current proof plan to finish, including tasks without
conformance review. Already running tasks retain their previous proof-plan closing contract,
but a new conformance request always requires a plan. Trivial tasks do not gain a mandatory
planning step. Manual evidence is attached to a commit too: after behavioral changes, repeat
the observation. Old manual evidence without commit metadata must be attached again before closing.

Binding obligations should be explicit ACs. Optional `## Constraints` bullets such as
`- C-01: Expose exactly the six public actions listed above.` apply to every task in the change.
Task-specific obligations belong in its ACs. The design critic checks for binding requirements
hidden only in explanatory prose. All design changes still require explicit reapproval.

New conformance requests require a current proof plan. Requests persist the approved design text,
its digest, requirement list, proof plan, verification-definition digest and evidence references.
Reviewers use these reserved sources, and deliver the usual report plus:

```json
{
  "coverage": {
    "AC-01": {
      "status": "satisfied",
      "implementation": "harness/execute.py:run",
      "assertion": "test_manifest_changed asserts Core was not called",
      "reason": "the assertion exercises the interval after preview",
      "evidence": ["evidence/CHG-1.1/<run>/execution-1.txt"]
    }
  },
  "deviations": []
}
```

Coverage must contain exactly every reserved obligation. Status is `satisfied`, `violated` or
`unverified`. Each satisfied AC cites its bound, passing acceptance evidence; shared evidence is
allowed but its assertions must establish each claim. A constraint assessed through code inspection
can cite the reserved `git:<target sha>` reference. A conformance pass cannot contain a deviation,
violation or unverified obligation. Changed definitions, policy or proof context invalidate the
review; missing reserved evidence also prevents a current pass. swfactory enforces report
completeness, not the truth of the reviewer's technical reasoning.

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
During development use focused tests; for final acceptance run swfactory verify directly.
Reviewers inspect recorded evidence and repeat tests when investigating a concrete gap.

## Reusing proven executions

A plain `task verify` reuses an execution when its stored result is `passed` and not `dirty`, the
stored plan and policy digests still match, its evidence file exists, and its commit is on the
branch and contains the last behavioral commit (`git.last_code_commit`), the same rule `finish`
applies. Nothing is reused while behavioral files are edited and not committed. A `ci` deferral is
reused while the task is still in `defer` mode. `[verify] ready` runs only when something has to.

## Memory paths and final review order

Prepare and commit memory before final verification, quality and conformance reviews. Configure
package prose destinations and behavioral documentation explicitly, for example:

```toml
[memory]
paths = ["docs/*.md", "docs/**/*.md", "harness/docs/*.md"]
behavior_paths = ["harness/docs/executable-guide.md"]
```

`paths` replaces the default prose destinations. Only `.md`, `.rst` and `.txt` files qualify as
memory; scripts and schemas remain behavioral even inside a documentation directory. Allowed
memory is exempt from product scope warnings. Ordinary prose does not invalidate behavioral
checks or quality, but changes after conformance require fresh conformance. `behavior_paths`
overrides the prose exemption for check freshness. Root instruction files remain behavioral.
The approved design and resolved verification commands have separate freshness checks. Changing
the memory policy itself invalidates verification and new managed reviews.

If a lesson arises after reviews, commit it and inspect `task show` for which reviews became
stale. Evidence stays valid while its inputs do, so a new `verify` runs only what lost it.

---

← [Previous: Review internals](reviews.md) · [Back to internals](index.md) ·
[Next: Measurement internals](measurement.md) →
