# Reviews that stop, stall or do not converge

- `limited`: the reviewer hit a usage limit. Tell the person when it resets and stop; do not cancel.
- 30 minutes after the launch with no result: ask the person to look at the reviewer's
  terminal (never read it yourself). Still working: 30 more
  minutes, once. Gone, stuck or still nothing: cancel and request the review again, once. If the
  replacement ends the same way, cancel it, block the task and say which review is stuck.
- Cancel with `swfactory task review-cancel <task> --review <id> --reason "..." --json`, only when
  the reviewer is known to be abandoned or the limit above is reached (also after a failed launch).
  Cancelling does not stop its agent; a late report stays in history only.
- Blocked as not converging: explain `review_diagnosis` (`swfactory status --json --full`) and the
  open findings, and stop.
