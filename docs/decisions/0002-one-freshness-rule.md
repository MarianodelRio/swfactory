# 0002 — One rule for what to repeat when the base branch moves

- Status: accepted
- Date: 2026-12-20

## Context

When the base branch moves, every place that holds evidence answered differently: `last_code_commit` counted a
merged-in base commit as one change of the task; verify and checks went stale for any behavioral file that
arrived; a review went stale for any incoming code and, if repeated, covered the whole diff again because its
base had moved; `task update` only warned. The result was too much repeated for unrelated code and, at landing,
nothing consulted at all (#159). Issue #186 asked for one rule.

## Decision

`freshness.decide(since, head, ...)` is the only place that says what the evidence taken at commit `since`
needs now that the branch is at `head`. Its input is the files that came from the base after `since`
(`git.incoming_files`: commits reachable from both `HEAD` and the base ref, not from `since`); the building
block for "docs or code" stays `file_policy.behavioral`. Verify, checks, finish and review call it and keep no
classifier of their own.

| What came in from the base | verify (and checks) | review |
|---|---|---|
| nothing, or only documentation, project memory or Factory records | keep | keep |
| code that does not overlap the task | repeat | keep |
| code that overlaps the task, or dependencies, configuration or migrations | repeat | repeat only what came in |

- **Overlap**: an incoming file the task changed (`git.changed_files`) or that matches a `scope` glob of the task.
- **Built-in risky paths**: dependency manifests and lockfiles (`pyproject.toml`, `uv.lock`, `package*.json`,
  `requirements*.txt`, `go.mod`/`go.sum`, `Cargo.*`, and the like); configuration files (`*.toml`, `*.yaml`,
  `*.yml`, `*.ini`, `*.cfg`, `.env*`); any `migrations/` folder; `.github/workflows/`; the paths of every
  `[approvals.categories]`; and the optional `[freshness] extra_risky_paths` (path globs).
- **The middle row is fixed.** There is no switch to make unrelated code repeat the review: the maintainer chose
  verify-repeat/review-keep, and a repository that wants more scrutiny for some files lists them in
  `extra_risky_paths`.
- **Own work versus incoming.** `git.last_code_commit` is the last behavioral change the task's own branch made:
  a merge counts only for what it resolved by hand. What arrived by merging the base is judged by `decide` alone.
- **"Repeat only what came in"** means a review is requested as a delta from the reviewed commit even though the
  base moved; the reviewer is given the incoming files and the diff since the reviewed commit.
- `decide` returns a `Decision` (`since`, `head`, `incoming`, `kind`, `verify`, `review`, `reasons`); each reason
  names a file and why (`pyproject.toml: dependency manifest`, `src/a.py: also changed by this task`).
  `task show --json` and `task update --json` print it as `freshness` (an additive key).

## Landing and #159

This ADR narrows #159, it does not close it. #159 (landing must not merge code nobody reviewed; its five
criteria) stays for an outside contributor and is not done here; `landing.py` and publish's merge path are
untouched. What this ADR provides is the rule it needs: `decide` is a pure function over `git.incoming_files`, so
`landing.land` can take a `gate: Callable[[str], str | None]` callback, like its existing `checks` callback, and
call it with the final tip just before the merge (after the base was merged and CI is green). `tasks.publish`
would pass a callback built on `freshness.decide(<commit of the last passing review>, tip, ...)` that returns a
reason, ending with the next step (`swfactory task review <id>`, a delta over the incoming files, then publish
again), when `review != "keep"`. `landing.py` then knows nothing of reviews or records.

## Consequences

- A merge from the base that only brings documentation or Factory records no longer asks for anything.
- Unrelated code asks for a new verify but no new review: less repeated than before, and a lower scrutiny of that
  code than a full review would give; `extra_risky_paths` and `[approvals.categories]` are the levers.
- Path heuristics for "dependencies and configuration" can miss code that reads a file not on the list.
- `last_code_commit` no longer reports merged-in base code as the task's change; anything that needs to know
  about incoming code must ask `freshness.decide`.
