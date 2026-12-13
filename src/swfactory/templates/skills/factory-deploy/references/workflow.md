# Queueing the deploy workflow

## Find it, never guess

`gh workflow list --json name,path,state`, then read candidates at the target commit
(`git show <sha>:<path>`): a `workflow_dispatch` trigger and a job with `environment: <env name>`
exactly. One match: confirm it with the person. None or several: show what you found; with none,
stop.

## Queueing is not approving

`gh api repos/{owner}/{repo}/environments/<env name>`. Trigger only if all hold:
- `protection_rules` has `required_reviewers` with at least one reviewer;
- that rule has `prevent_self_review: true`;
- the deploying job references this environment.

Report `can_admins_bypass`, any `wait_timer` and branch policy.

**Otherwise (or on an error, or no such environment) trigger nothing**: say what is missing
(Settings → Environments → <env> → Required reviewers, with "Prevent self-review") and how they run
it: `gh workflow run <file> --ref <base>`, or Actions → Run workflow.

**If all hold**, first say that running it only **queues** it: it waits for review and nothing
reaches the environment until a required reviewer, not the triggering identity, approves on GitHub.
On their explicit go-ahead:
1. `workflow_dispatch` takes a branch, not a SHA: `git fetch origin` and check `origin/<base>` is
   still the checked SHA; if it moved, redo readiness.
2. `gh workflow run <file> --ref <base>` (`-f key=value` only for inputs they gave).
3. `gh run list --workflow <file> --branch <base> --json databaseId,status,url,headSha`: confirm the
   `headSha` and that it awaits review, and give the URL.

Never retry a failed or rejected run by yourself.
