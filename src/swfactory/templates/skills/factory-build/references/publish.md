# Publish problems

- **`gh` missing or push rejected**: report it; the branch stays and the person opens or merges the
  PR. A merge GitHub refuses (conflicts, protection, red CI) leaves the PR open.
- **`ci.status` = `failed`**: read the checks (`gh pr checks <number>`), then
  `swfactory task rework <task> --feedback "<failing checks and why>" --json` and continue in this
  session as the new attempt: fix, verify, review, finish, publish (same PR).
- **`pending`**: the wait ran out; publish again with `--wait-ci 30`, or tell the person.
- **`mergeable` is `UNKNOWN`**: GitHub is computing it. Check about every 30 seconds, at most 10
  times; then say mergeability could not be confirmed and stop.
- **`CONFLICTING`**: `git fetch origin <base>`, `git merge origin/<base>` (never rebase), resolve,
  commit, `swfactory task verify <task> --json`, publish again. Conflicts you cannot resolve with
  what the task knows: tell the person instead of guessing.
