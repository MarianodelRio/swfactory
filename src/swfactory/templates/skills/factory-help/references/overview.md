<!-- factory-template: skills/factory-help/references/overview.md@7 -->
# swfactory in short

Talk to the agents in English or Spanish (the examples below show both). What they write to the
repository — designs, commits, PRs, docs, memory — follows `[language] artifacts` (default `en`).

## Skills

| Skill | What for |
|---|---|
| `/factory-init` | Prepare or update the repository: investigates it with subagents, asks every decision with a recommendation, applies one confirmed plan (create, modify, delete, respect, migrate from another workflow) with backups, and tries the setup and checks in a throwaway workspace. |
| `/factory-design <what>` | Design a change: an outline first, then the design with acceptance criteria and tasks. Approve it with "approve CHG-12" ("apruebo CHG-12"). |
| `/factory-build <task>` | Build approved tasks: each in its own Orca workspace with a lead agent ("with claude opus 5.5, review codex" / "con claude opus 5.5, revisa codex"). Several at once: "12.1 12.2", "CHG-12", "all the ready ones" ("todas las ready"). |
| `/factory-quick <what>` | A small change without design or workspace: change, checks, commit, PR or merge. |
| `/factory-status` | How everything goes, what needs the person, notes and pauses, recovering or re-launching a task, merges, cleanup, memory. |
| `/factory-board` | The live board in an Orca tab or the browser: Planning (ideas, features, designs; send tasks to To do) and Development (To do, In progress, In review, Done; start tasks, request changes). |
| `/factory-swarm` | Fan a research or review question with independent parts out to parallel read-only subagents and merge their answers, keeping disagreements visible. |
| `/factory-deploy` | Check that merged work is ready for a declared environment and queue a deploy that a human must approve on GitHub, or give you the command. It never deploys or approves. |
| `/factory-improve` | Study past tasks you name and propose, with evidence, how to improve swfactory itself. |
| `/factory-help` | This help. |

## The flow

design → "approve CHG-12" → `/factory-build 12.1` (workspace, branch pushed, lead agent) → tests,
code, checkpoints → verify (checks and every criterion, with evidence) → review → memory →
finish (`to_merge`) → publish: a PR the person merges, or a merge right away (the task's
`integrate`) → `done` once merged → tasks that depended on it become `ready` → remove the workspace.

## Ids

A change is `CHG-12` (folder `.factory/changes/CHG-12-<slug>/`), its tasks `CHG-12.1`, `CHG-12.2`.
They can be typed short: `12`, `12.1`. Ids like `CHG-0012-01` from earlier versions still work.

## Task states

| State | Meaning | Next |
|---|---|---|
| `pending` | A dependency is not `done` yet, or the design awaits approval | Finish and merge the dependency |
| `ready` | Can start | `/factory-build <task>` |
| `in_progress` | The lead agent works | Watch, leave a note, wait |
| `in_review` | Review running | Wait |
| `blocked` | Paused, design changed, review not converging, a decision or a missing dependency | Resolve it, then unblock; or hand it to another agent |
| `interrupted` | The lead's terminal closed early | "recover <task>" ("recupera <task>") |
| `to_merge` | Finished; not merged yet | Publish; merge the PR |
| `done` | Merged into the base branch | Nothing (remove its workspace if offered) |

## What to say

- "approve CHG-12" / "reject CHG-12 because …" (Spanish: "apruebo CHG-12" / "rechaza CHG-12 porque …")
  — approve or reject a design (always explicit; "OK", "go ahead", "vale", "adelante" do not count).
- "leave a note on 12.1: …", "pause 12.1" ("deja una nota en 12.1: …", "pausa 12.1") — talk to a
  running lead.
- "recover 12.1", "relaunch 12.1 with claude" ("recupera 12.1", "relanza 12.1 con claude") — recover
  an interrupted task or change its agent.
- "12.1 is already merged" ("12.1 ya está mergeada") — when swfactory cannot see a merge.
- "sync" ("sincroniza") — fetch `origin` and update the base branch.
- "open the board", "how is everything going?", "how is the memory?" ("abre el tablero",
  "¿cómo va todo?", "¿cómo está la memoria?").

## Configuration (`.factory/config.toml`)

`[checks]` test, lint, typecheck, build commands · `[review]` mode (`auto`, `always`, `never`)
(`auto`/`always`/`never`), `max_failed_rounds` · `[git]` `pr_on_done` (`offer`/`always`/`never`),
`integrate` (`pr`/`merge`), `cleanup` (`ask`/`always`/`never`) · `[agents]` default lead and reviewer providers ·
`[models.<provider>]` model and effort of the lead, reviewer, advisor and workers · `[board]` port, idle minutes · `[language]` `artifacts` · `[docs.adr]`
`dir`, `filename_regex`, `superseded_marker` · `[[environments]]` the environments the repo has.

## Updating the Factory

`uv tool upgrade swfactory`, then `swfactory install-skill`, then `/factory-init` in each project:
it updates the skills (files you customized are shown as a diff, never overwritten). From 1.x:
`/factory-implement` became `/factory-build`, `done` now means merged (tasks finished before are
checked once and may go back to `to_merge`), and older ids keep working.
