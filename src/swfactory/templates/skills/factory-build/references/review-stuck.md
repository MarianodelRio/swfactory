# Reviews that stop, stall or do not converge

- `limited`: the reviewer hit a usage limit. Tell the person when it resets and stop; do not cancel.
- `reviewer_ended` (`task show`, `status`) or `stalled` in the `task wait` answer: the reviewer's agent
  ended or has been idle for 45 s with no valid report (a saved report is delivered first, so this is
  rare). Before cancelling a review that reads "ended", run `swfactory agent status <run>` outside any
  sandbox (or ask the person). Cancel that review and request another, with its `next_step`; if the
  replacement ends the same way, go on as below. A reviewer that `waits for the person` is not stalled:
  tell the person to answer it.
- 30 minutes after the launch with no result: ask the person to look at the reviewer's
  terminal (never read it yourself). Still working: 30 more
  minutes, once. Gone, stuck or still nothing: cancel and request the review again, once. If the
  replacement ends the same way, cancel it, block the task and say which review is stuck.
- Cancel with `swfactory task review-cancel <task> --review <id> --reason "..." --json`, only when
  the reviewer is known to be abandoned or the limit above is reached (also after a failed launch).
  Cancelling closes the reviewer's agent; a late report stays in history only.
- Blocked as not converging: explain `review_diagnosis` (`swfactory status --json --full`) and the
  open findings, and stop.
