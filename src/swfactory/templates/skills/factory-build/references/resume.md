# Resuming, relaunch and rework

- **Blocked**: tell the person why and ask; with their OK `swfactory task unblock <task> --json`.
  A `design_changed` block waits for the design's approval; after it, read `design_path` again.
  Never unblock a `usage_limit` block yourself.
- **Resumed or relaunched after a usage limit**: re-read `swfactory task show <task> --json --full`,
  check `git status`, the last commits and pending reviews, and carry on. After a relaunch,
  `previous_limit` says what stopped the previous lead; its unfinished reviews are cancelled, so
  request the ones still needed.
- **Recovered attempt** with reviews: verify again; review only if `review_status` is not `passed`.
- **Rework** (the last `record.rework` entry's `attempt` is the current attempt): the person asked
  for changes to the finished work, and the feedback is the job. Read it, what the branch has
  (`git log origin/<base>..HEAD`) and the PR; make exactly those changes, then verify, review,
  finish and publish: the same PR gets the commits. If it needs a design change, block instead.
