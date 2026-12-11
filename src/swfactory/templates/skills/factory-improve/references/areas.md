<!-- factory-template: skills/factory-improve/references/areas.md@1 -->
# Areas to investigate

One worker per area (more when an area is big: split by role, task or week). Each gets the scope,
the relevant part of the extract and audit JSON, read-only limits, and returns `facts` (evidence,
`verified: ran|read|inferred`), `judgement` apart, then `unknowns`.

1. **Main-checkout sessions** (`repo`): classify each (init, design, launcher, repair, other). What
   did people do by hand that a skill or command should do? Which Factory files did they edit, and why?
2. **Task sessions by role** (lead, review, other; `attribution`, `continues`): read the transcripts
   in depth. Which instruction caused a repeated mistake, rework or wasted spend? Legitimate
   complexity or a real problem?
3. **Errors and verifies** (`swfactory_errors`, `verifies`): the codes that repeat per command, what
   the agent did next, runs that timed out or were killed, slow checks, verifies repeated without
   change.
4. **Installed skills against repo rules** (`improve audit --installed`): `drifted`, `customized`,
   `unknown` files, size and duplicates, and the `rules` lines: contradictions between skills and
   `AGENTS.md` / `docs/conventions.md`, and rules the skills ignore. Code finds lines; this worker
   judges.
5. **Git history, PRs and CI** in the scope: reverts, fixup chains, reworked or long-lived PRs, red CI,
   review findings that came back, commits made outside a task.
6. **`.factory` state and evidence**: attempts, reviews, recoveries, unblocks, approvals, designs
   and the evidence recorded per criterion: gaps, stale or missing proof, state the CLI left odd.
