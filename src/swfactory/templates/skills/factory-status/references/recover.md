# Recovering an interrupted task, or handing a task to another agent

Also for a `blocked` task whose agent cannot go on (out of quota, stuck) when the person wants
another agent or provider to take over ("relaunch CHG-12.1 with claude opus" / "relanza CHG-12.1 con claude opus"). A
`design_changed` block cannot be recovered: the design is approved again first.

1. `swfactory task recover <task> --json` (no changes): task, workspace, branch, `git_status`,
   commits, last checkpoint, `acceptance` (with evidence), `missing_acceptance`, `reviews`, `liveness`,
   `broken_link` and a `proposal`.
2. Compare the acceptance criteria with the evidence and summarize what is missing in plain words
   (omit JSON or branch jargon unless asked).
3. Decide with the person:
   - `liveness: alive` → propose continuing in its terminal (**Open terminal** on the board). If the
     person says it is abandoned (out of quota, stuck, they want another agent), confirm with
     `--replace` in step 4, which stops it.
   - `liveness: finished` or the task is `interrupted` → propose `swfactory task resume <task> --json`:
     the same agent continues its conversation, and nothing below is needed. If it answers
     `session_unknown`, or they want another agent, launch a new one in the same workspace.
   - `liveness: unknown` → say that swfactory cannot tell; the person decides whether the previous
     session is gone.
   - `broken_link: true` → the workspace was deleted outside the Factory: ask the person what to do.
   - If more context is needed and, in Orca, its session search is enabled, add excerpts with
     `orca search "<task>" --json`.
4. Only after the person confirms: `swfactory task recover <task> --confirm --json` (plus
   `--replace` when they said the live session is abandoned). It closes the previous attempt, opens
   a new one and reassigns the claim; a blocked task returns to `in_progress`. Uncommitted changes
   stay as they are. A task interrupted in review returns to `in_progress`: the new lead verifies
   and reviews again, and the reviews already recorded are kept.
5. Launch the lead for the new attempt: `swfactory task launch <task> --agent <agent> --reviewer <reviewer> --json`,
   with the providers the person chooses (what is left out stays as in the previous attempt; `swfactory task show --full` has them);
   their models come from the config. It continues from the last
   checkpoint.
