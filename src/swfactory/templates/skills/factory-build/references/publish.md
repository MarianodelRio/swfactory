# Publish problems

- **`gh` missing or push rejected**: report it; the branch stays and the person opens or merges the
  PR. A merge GitHub refuses (conflicts, protection, red CI) leaves the PR open.
- **`ci.status` = `failed`**: read the checks (`gh pr checks <number>`), then
  `swfactory task rework <task> --feedback "<failing checks and why>" --json` and continue in this
  session as the new attempt: fix, verify, review, finish, publish (same PR).
- **`pending`**: the wait ran out; publish again with `--wait-ci 30` (run in the background and end
  your turn as for verify), or tell the person.
- **`mergeable` is `UNKNOWN`**: GitHub is computing it. Check about every 30 seconds, at most 10
  times; then say mergeability could not be confirmed and stop.
- **`CONFLICTING`**, or publish says the base moved and merging it conflicts (`data.conflicts` lists
  the files): `swfactory task update <task>` (it merges `origin/<base>`, never a rebase), resolve,
  commit, publish again (it tests the result before merging). Conflicts you cannot resolve with
  what the task knows: tell the person instead of guessing.
- **Base moved** (`merge` mode): publish merges `origin/<base>` into the branch and pushes it,
  waits for the CI of that new commit, and merges only that commit. If it did not finish
  (`next_step`), publish again with `--wait-ci 30` (in the background, ending your turn as for
  verify); another task landing at the time also makes it wait.
- **`review_of_incoming` (`started: true`)**: code the task depends on arrived from the base since its
  review, so publish started a review of only those files. Run
  `swfactory task wait <task> --review --json`, then publish again; if the review found problems,
  stop and tell the person in one sentence (what came in and what the reviewer found).
