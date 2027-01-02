# swfactory in short

Talk to the agents in English or Spanish (the examples below show both). What they write to the
repository — designs, commits, PRs, docs, memory — follows `[language] artifacts` (default `en`).

## Skills

| Skill | What for |
|---|---|
| `/factory-init` | Prepare or update the repository: investigate, ask each decision, apply one confirmed plan with backups, try the checks. |
| `/factory-design <what>` | Design a change: outline, then acceptance criteria and tasks. Approve with "approve CHG-12" ("apruebo CHG-12"). |
| `/factory-build <task>` | Build approved tasks, each in its own workspace ("with claude, review codex" / "con claude, revisa codex"; also `antigravity`, "gemini" or "agy", and `grok`). Several: "12.1 12.2", "CHG-12", "todas las ready". |
| `/factory-quick <what>` | A small change without a design, in its own worktree. |
| `/factory-status` | Progress, what needs you, notes and pauses, recovery, merges, cleanup, memory. |
| `/factory-board` | The live board: planning and development. |
| `/factory-swarm` | Fan independent research or review questions out to parallel read-only subagents. |
| `/factory-deploy` | Check merged work is ready for an environment; queue a human-approved deploy or give you the command. Never deploys. |
| `/factory-improve` | From past tasks you name, propose how to improve swfactory. |
| `/factory-help` | This help. |

## The flow

design → "approve CHG-12" → `/factory-build 12.1` (workspace, branch pushed, lead agent) → tests,
code, checkpoints → verify (checks and every criterion, with evidence) → review → memory →
finish (`to_merge`, its pull request opened) → merge → `done` → tasks that depended on it become `ready`
→ remove the workspace.

## Modes

The mode decides who starts tasks and who merges them (`swfactory pilot status` says which is on;
switch it on the board or with `swfactory pilot mode`).

- **Copilot** (default): you start tasks; a finished task gets its PR; you ask to merge it
  ("merge 12.1", `swfactory task merge`), or merge it on GitHub.
- **Autopilot**: the factory starts tasks from To do (up to N), fixes a red CI once, resumes after a
  usage limit, and merges, while the board runs.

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
| `done` | Merged into the base branch | Nothing (cleaned up automatically when `git.cleanup` is on) |

## What to say

- "approve CHG-12" / "reject CHG-12 because …" ("apruebo CHG-12" / "rechaza CHG-12 porque …"):
  always explicit; "OK", "go ahead", "vale" do not count.
- "leave a note on 12.1: …", "pause 12.1" ("deja una nota en 12.1: …", "pausa 12.1").
- "recover 12.1", "relaunch 12.1 with claude" ("recupera 12.1", "relanza 12.1 con claude").
- "merge 12.1" ("fusiona 12.1"), "12.1 is already merged" ("12.1 ya está mergeada"), "sync"
  ("sincroniza").
- "open the board", "how is everything going?", "how is the memory?" ("abre el tablero",
  "¿cómo va todo?", "¿cómo está la memoria?").

## Configuration (`.factory/config.toml`)

`[checks]` test, lint, typecheck, build · `[review]` `mode` (`auto`/`always`/`never`),
`max_failed_rounds` · `[git]`
`cleanup` (`true`/`false`) · `[agents]` default providers · `[terminal]` `open` (`auto`, `orca`, `manual` or a terminal)
· `[workspace]` `root`, `copy`, `setup`, `archive` · `[models.<provider>]` model and
effort per role · `[board]` port · `[language]` `artifacts` · `[docs.adr]` ·
`[[environments]]`; also `[verify]`, `[review] instructions`, `[approvals.categories]`,
`[memory]` and a check's `ci` and `cwd`: see
https://github.com/MarianodelRio/swfactory/blob/main/docs/guide/configuration.md

## Updating the Factory

`uv tool upgrade swfactory`, `swfactory install-skill`, then `/factory-init` in each project
(customized files are never overwritten). Older ids keep working.
