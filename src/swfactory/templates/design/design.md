<!-- factory-template: design/design.md@11 -->
<!-- Replace CHG-N with the id reserved by `swfactory design register` (e.g. CHG-12; tasks CHG-12.1, CHG-12.2). Keep the design proportional
     to the change; delete these comments. Headings stay in English; the content is in the
     configured language (`[language] artifacts`). -->
# CHG-N — Title

## Context
Verified current behaviour, with file references.

## Goal and scope
What changes. In scope / out of scope.

## Acceptance criteria
<!-- For every asynchronous or deferred action (including a success message before it is applied),
include an AC for what the person sees when it fails later and when retries run out. Prove two
parts working together with both real parts; fake only external services. -->
- AC-01: Given …, when …, then … — verified by: test/command
- AC-02: Given …, when …, then … — verified by: manual/visual step

## Approach
Chosen solution and alternatives considered, with trade-offs.
Decisions to record as ADR. Existing decisions respected or superseded.

## Constraints
<!-- Optional change-wide obligations applying to every task.
Example bullet: - C-01: The public API exposes exactly the six actions listed in the approach.
Use ACs for task-specific behavioral obligations. Remove this section when unnecessary. -->

## Backward compatibility and rollback
What changes for existing data and already-deployed clients, and how to roll this change back.
<!-- Optional: use it when the change touches a live/production system's data, schema or
already-deployed clients (migrations, stored formats, public APIs). State what changes for existing
data and clients, if anything, and how this specific change could be rolled back if something goes
wrong after it ships. Remove this section when unnecessary. -->

## Implementation notes
<!-- Include who runs each write; who else writes this data (and check credential, network, queue). -->
Files and modules to touch, patterns to follow (with paths),
interfaces between tasks, known pitfalls.

## Tasks
```yaml
- id: CHG-N.1
  title: …
  depends_on: []
  complexity: normal
  review: true
  scope: ["src/…/**"]          # optional
  brief: |                     # always: 2-6 lines. Starting points, not orders (other tasks may change that code)
    Goal in two or three sentences. Read first: src/…/file.py. Copy the pattern of …. Avoid ….
  integrate: pr                # optional: pr (the person merges) or merge; default git.integrate
  # Optional: ci_checks: local  # run the `ci = true` checks locally too (high-risk changes)
  # Optional: verification: {behavior: "pytest tests/test_behavior.py"}
  acceptance:
    # Shared forms: AC-01: {check: test} or AC-01: {verification: behavior}
    AC-01: "pytest …"            # one program and its arguments, run without a shell
    AC-02: manual                # proven by a person or a screenshot
```

## Risks and open questions
Only what is unresolved, with its impact.
