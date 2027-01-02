# Concepts

What swfactory is, its key ideas, who does what, the life of a change and the task states.

## What it is

swfactory is a local software factory for coding agents (Claude Code, Codex, Antigravity, Grok Build): a method plus the
tools that enforce it, steered from a live board. Every change goes through the same steps:

**design → approve → implement in an isolated workspace → verify with evidence → review →
publish → remember what was learned**

It is made of:

- **Ten skills** you call in plain language from an agent terminal: `/factory-init`,
  `/factory-design`, `/factory-build`, `/factory-quick`, `/factory-status`, `/factory-board`,
  `/factory-help`, `/factory-improve`, `/factory-swarm` and `/factory-deploy`.
- **The board**, a live page in any local browser (or an Orca browser tab): the control room. You turn ideas into
  designs, approve them, send tasks to To do, start and merge them, and see what each task needs; answers go
  in the agent's terminal, and recovery goes from chat or the CLI. See [the board](board.md).
- **A small CLI**, `swfactory`. The skills use it for everything that must be exact: approvals, task
  claims, state and evidence. You don't need to use it, but you can.
- **Readable files** in your repository (`.factory/`, `AGENTS.md`, `docs/`) that hold the designs,
  the task state and the project's memory.

swfactory creates a workspace (a Git worktree with its own branch, in `<repo>-worktrees/`) for each
task, opens each agent in a terminal (Orca when running, your system's terminal, or a command you
run yourself), and supervises them. When Orca is running, it also shows each task as a card in its
sidebar.

You can talk to the agents in English or Spanish; what they write to the repository is in the
language set by [`language.artifacts`](configuration.md) (English by default).

### What it is good for

- Changes big enough to deserve a design: a feature, a refactor, an integration. Small edits don't
  need a design: use `/factory-quick` (which runs in its own worktree on a `quick/<slug>` branch).
- Working on several tasks at once without them stepping on each other: each task has its own
  workspace and branch, and your main session stays free.
- Knowing that "done" means proven: each acceptance criterion has recorded evidence, the checks
  pass and the reviews passed on the final code.
- Continuing work with another agent or provider: everything needed is in files, not in a chat.

### What it never does

It never deploys or force-pushes. `/factory-deploy` can queue a deploy workflow run, but only
when GitHub itself still requires a different human to approve it before anything reaches
production — triggering that wait is never the same as deploying. It merges only what you
ask to merge, or finished work when you turn on [Autopilot](pilot.md), and it
only deletes merged branches and, by default (`git.cleanup = true`), stops idle agents and removes
a clean workspace 10 minutes after a merge (`git.cleanup = false` turns it off). It never approves a
design without your explicit message or **Approve** click. It never deletes or
overwrites your files without showing you first and keeping a backup.

## Key ideas

| Term | Meaning |
|---|---|
| **Change** (`CHG-1`) | One piece of work you want: a feature, a fix, a refactor. It has one design. Its folder carries a short slug: `.factory/changes/CHG-1-weekly-recurrence/`. |
| **Design** | `.factory/changes/CHG-1-…/design.md`: context, goal and scope, acceptance criteria, approach, tasks, risks. Written by the agent, approved by you. |
| **Task** (`CHG-1.1`) | A slice of a change that one agent implements in one workspace. A change has one or more tasks; a task can depend on others. You can type it short: `1.1`. Its workspace and branch are named after it and its title (`chg-1.1-recurrence-model`). |
| **Acceptance criterion** (`AC-01`) | A verifiable statement ("Given …, when …, then …") and how it is checked: a command, or `manual` with an evidence file. |
| **Evidence** | The recorded output of each check and criterion, saved under `.factory/state/evidence/`. |
| **Checks** | The project's own test, lint, typecheck and build commands, configured once in `.factory/config.toml`. |
| **Review** | One independent review of the finished code: that it does what the approved design says (*conformance*) and that it is well built (*quality*). |
| **Lead agent** | The agent that implements a task, inside the task's workspace. |
| **Memory** | What the project learns, kept in `AGENTS.md` and `docs/`: decisions (ADRs), working agreements, known pitfalls, architecture and product notes. |

### Who does what

| You | The agents | swfactory |
|---|---|---|
| Ask for changes, say OK to outlines, **approve or reject** designs, answer questions, accept or decline working agreements, review and **merge** PRs | Research, design, implement, test, verify, review, propose memory updates, push the task branch | Workspaces and branches, launching and supervising agents, task state and evidence (and Orca integration when running) |

## The life of a change

```mermaid
flowchart LR
    Idea["Idea"] --> Design["Design"]
    Design --> Approval["Your approval"]
    Approval --> Tasks["Tasks ready"]
    Tasks --> Build["Build and verify"]
    Build --> Review["Review"]
    Review -->|findings| Build
    Review --> PR["Pull request"]
    PR --> Merge["Merged"]
```

1. `/factory-design <what you want>` (or **Design** on the board): the agent researches the code,
   shows a short outline, waits for your OK, then writes `design.md`, validates it and self-reviews it,
   and gives a short summary asking you to approve after you answer it.
2. You approve it ("approve CHG-1", or **Approve** on the board). Its tasks become `ready`, or
   `pending` while a task they depend on is not merged.
3. `/factory-build CHG-1.1` (or **Start** on the board): a workspace and a branch, and a lead agent
   that writes tests first, then the code, and verifies the project checks and every criterion.
4. Another agent reviews it; the lead fixes what it finds.
5. The lead updates the memory and finishes, which opens the task's pull request. You ask to merge it
   (`swfactory task merge <task>` or **Merge** on the board), or [Autopilot](pilot.md) merges it.
6. Merged: tasks that depended on it become ready, and the workspace can be removed.

## Task states

```mermaid
stateDiagram-v2
    direction LR
    [*] --> pending
    [*] --> ready
    pending --> ready: dependency merged
    ready --> in_progress: start
    in_progress --> in_review: review
    in_review --> to_merge: finish
    in_progress --> to_merge: finish (no review)
    to_merge --> in_progress: changes asked
    to_merge --> done: merged
```

While it is worked on, a task can also be `blocked` (you paused it, or its design changed) or
`interrupted` (its agent stopped): it goes back where it was once you unblock, recover or resume it.

| State | Meaning | What to do |
|---|---|---|
| `pending` | A dependency is not `done` yet, or the design waits for your approval again | Finish and merge the dependency, or approve |
| `ready` | Can start | `/factory-build <task>` |
| `in_progress` | The lead agent is working | Watch, leave notes, or wait |
| `in_review` | Implemented; the review is running | Wait for its result (`task wait`), fix and re-review if needed, then `finish` |
| `blocked` | Paused, design changed, review not converging, or a decision is needed | Resolve the reason, then unblock |
| `interrupted` | The lead stopped before finishing | `recover <task>` (Spanish: `recupera <task>`) |
| `to_merge` | All closing criteria met; its work is not in the base branch yet | Publish, then review and merge the PR |
| `done` | Merged into the base branch (seen by swfactory, or you said so) | Nothing |

A task moves from `to_merge` to `done` by itself: `/factory-status`, `swfactory sync`, claiming a
task and the board (once a minute) fetch `origin` and look. A pull request merged on GitHub counts,
also when it was squashed or rebased; without a pull request, the branch's commits must be in the
base branch. If swfactory cannot see it (a squash without `gh`, for example), say "CHG-12.1 is
merged" (Spanish: "CHG-12.1 ya está mergeada"; `swfactory task merged <task> --confirm`, after
checking it really was merged). A pull request
closed without merging puts the task in **Stopped**. Tasks finished with an older version (`done`
before it was merged) are checked once: merged ones stay `done`, the others go back to `to_merge`.

A change is **in design** while its design is missing or has problems that would stop its approval,
**awaiting approval** while a complete design has no valid approval (also after editing an approved
design), **approved** once you approve it, **rejected** if you reject it, and **done** when all its
tasks are done.

---

← [Previous: Getting started](getting-started.md) · [Back to the guide](../guide.md) ·
[Next: Preparing a repository](init.md) →
