# Product

## What it is

A local software factory for coding agents (Claude Code, Codex, Antigravity): a method and the tools that
enforce it. Every change goes through design → approve → implement in an isolated workspace →
verify with evidence → review → publish → remember what was learned. It is one system with three
parts:

- **Skills** (`/factory-*`) — how the agents work: they design, build and review.
- **The board** — your control room in the browser: plan, approve, start and follow every task.
- **The `swfactory` CLI** — the engine underneath: task state, checks and evidence.

See the [user guide](guide.md) for the full walkthrough.

## Who it is for

A person who directs one or more coding agents to build a real codebase, and wants
"done" to mean proven (recorded evidence per acceptance criterion, passing checks, passed
reviews) rather than "the agent said so."

## What it is not

- Not a coding agent — Claude Code, Codex or Antigravity writes the code; swfactory manages the worktrees,
  terminals, method and record (task state, evidence, memory).
- Not for changes too small to deserve a design (`/factory-quick` instead).
- Not a deployment tool: it never deploys or force-pushes, and merges only what you chose to
  merge (a task with `integrate: merge`, a quick change, or when **Autopilot** mode is on).

## Main flows

- `/factory-init` — prepare or update a repository for the method.
- `/factory-design` → `/factory-build` (or `/factory-quick`) — the change lifecycle in
  [the life of a change](guide/concepts.md#the-life-of-a-change).
- `/factory-board` — the control room: plan, approve, start tasks and see what needs you;
  `/factory-status` for the same from the terminal.
- `/factory-improve` — evidence-based self-improvement of swfactory itself: a swarm reads past sessions, errors,
  history and installed skills (`swfactory improve extract`/`audit`).
