<!-- factory-template: docs/product.md@1 -->
# Product

## What it is

A method for building software with coding agents (Claude Code, Codex), plus the tools that
enforce it: design → approve → implement in an isolated workspace → verify with evidence →
review → publish → remember what was learned. See the [user guide](guide.md) for the full
walkthrough.

## Who it is for

A person who directs one or more coding agents through Orca to build a real codebase, and wants
"done" to mean proven (recorded evidence per acceptance criterion, passing checks, passed
reviews) rather than "the agent said so."

## What it is not

- Not an agent runtime or a worktree manager — Orca does that; swfactory brings the method and
  keeps the record (task state, evidence, memory).
- Not for changes too small to deserve a design (`/factory-quick` instead).
- Not a deployment tool: it never deploys or force-pushes, and only merges tasks designed with
  `integrate: merge`.

## Main flows

- `/factory-init` — prepare or update a repository for the method.
- `/factory-design` → `/factory-build` (or `/factory-quick`) — the change lifecycle in
  [the life of a change](guide/concepts.md#the-life-of-a-change).
- `/factory-status` / `/factory-board` — see what needs attention.
- `/factory-improve` — evidence-based self-improvement of swfactory itself, from past task
  sessions (`swfactory improve extract`/`audit`).
