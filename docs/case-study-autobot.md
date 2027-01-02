# Case study: 49 tasks on a production project

autobot is another repository of swfactory's maintainer, a system in production. Its agents work
through swfactory, in Autopilot: the factory starts each task, builds it, proves it, has it reviewed
and merges it on its own. The maintainer approves the designs and does not merge by hand. This page
is what 49 of those tasks cost in time and tokens, what kept that autonomy safe, and where the cost
was wasted.

Read it as one data point: one repository, one person, three weeks of December 2026, mostly
**swfactory 4.3.1**. 4.4 changed several things measured here, and **the effect is not measured
yet**. The source is [issue #9](https://github.com/MarianodelRio/swfactory/issues/9).

## Autonomous, with guard rails

What the factory did on its own, and what stopped a bad change on the way:

- **Nothing starts without an approved design.** Each task comes from a design the maintainer
  approved, with its acceptance criteria written down before any code.
- **Every criterion is proved.** A task finishes only when each acceptance criterion's test or
  command has passed, together with the repository's checks.
- **A second agent reviews, and it catches things.** 12 of 90 reviews failed the work and sent it
  back; a task waited a median of 2 minutes for its reviewer.
- **The merge waits for green CI.** A red check stops the merge instead of landing it.

In the last 22 tasks, the median task went from being claimed to merged in 54 minutes.

## Time per task

Minutes, median / p90. p90 means nine tasks out of ten took that long or less. Times include
overnight idle time.

| Phase | All 49 tasks | Last 22 |
|---|---|---|
| **Claim to merged** | **69 / 142** | **54 / 89** |
| Claim to first review request | 31 / 69 | 25 / 57 |
| Review request to `task finish` | 6 / 41 | 13 / 23 |
| `task finish` to merged (CI, merge, waiting for the person) | 10 / 64 | 10 / 25 |
| Verify, inside the phases above (queue included) | 13 / 49 | 24 / 38 |
| Waiting for the reviewer | 2 / 6 | 2 / 4 |

## What worked

- **Autonomy, end to end.** 49 tasks reached `main` in three weeks with one person approving designs,
  not steering each task.
- **Reviews were cheap and useful.** A task waited a median of 2 minutes for its reviewer, and 12 of
  90 reviews failed the work. We will not trim them.

## What did not

- **Verify was the biggest use of active time:** 537 of 1,013 active minutes (53%) in the last 22
  tasks.
- **Many verifies repeated a pass.** 34 of them only re-checked after a passing one (331 minutes),
  because `main` had been merged in or something changed later.
- **The lead's context was the biggest use of quota.** 32 Claude lead runs read 533M cached tokens,
  half of it in calls with more than 200k of context. How cached reads count against a subscription
  quota is not public.
- **Measuring it was manual work.** Queue time and the reason for each repeated verify were not
  recorded. We derived them from other records.

## What changed because of it

The numbers became a plan of five issues. None of them is done yet (2 January 2027):

| Issue | Aim |
|---|---|
| [#691](https://github.com/MarianodelRio/swfactory/issues/691) | The lead stops catching up with `main` after review when the merge will do it |
| [#692](https://github.com/MarianodelRio/swfactory/issues/692) | Keep lead and designer context bounded |
| [#693](https://github.com/MarianodelRio/swfactory/issues/693) | Record time and tokens per task |
| [#694](https://github.com/MarianodelRio/swfactory/issues/694) | Suggest a cheaper verify setup from measured runs |
| [#695](https://github.com/MarianodelRio/swfactory/issues/695) | Show and reduce the verify queue |

4.4 already touched some of the same ground: code arriving from `main` is reviewed again only when
it changes a file the task also changed, `/factory-init` offers to leave checks to CI when CI runs
them, and run records keep each session's tokens. We do not know yet how much that saves.

If you have run several tasks, [tell us](https://github.com/MarianodelRio/swfactory/issues/9) which
steps felt wasteful and which paid off.
