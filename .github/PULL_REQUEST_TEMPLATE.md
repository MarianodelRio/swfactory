<!-- Title: type(area): summary — for example "fix(board): show the task status once in the drawer". -->

## What and why

<!-- One concern per PR. If it fixes or implements an issue, keep exactly this form so it closes on merge. -->
Closes #

## How it was verified

<!-- For each acceptance criterion of the issue or design: the test, command or check that proves it.
     Without criteria, say how you ran it end to end. -->

| Criterion | Proven by | Result |
|---|---|---|
|  |  |  |

- [ ] Touched tests (and `-m unit` for shared changes), `uv run ruff check .` and `uv run mypy src` pass; CI runs the full suite
- [ ] A `changes/` fragment, if the change is user-visible
- [ ] Skill, role or prompt template changed: its `@N` mark is bumped

## AI disclosure

- [ ] If an agent wrote this, I named it and the model above, and I reviewed and ran the result myself
