# How swfactory compares

Many open-source projects give coding agents a workflow. They overlap, and several combine well.
This page is a short, honest map, as we understand each project in January 2027 — check their
own documentation, which changes fast, and open an issue if something here is wrong.

## In one line each

- **Plain Claude Code, Codex, Antigravity or Grok Build** (with a good `AGENTS.md` / `CLAUDE.md` and plan mode): the
  lightest option. No extra tools; the method lives in your prompts.
- **[Spec Kit](https://github.com/github/spec-kit)** (GitHub): spec-driven development — a
  constitution, then spec, plan and tasks generated step by step, for many agents.
- **[OpenSpec](https://github.com/Fission-AI/OpenSpec)**: lightweight specs that describe changes
  as deltas to the existing behavior; popular for brownfield work, for many agents.
- **[Superpowers](https://github.com/obra/superpowers)**: a skill pack for how the agent works —
  brainstorming, plans, strict test-driven development, systematic debugging, subagent reviews;
  installed as a plugin, for many agents.
- **[BMAD-METHOD](https://github.com/bmad-code-org/BMAD-METHOD)**: agile roles played by agents
  (analyst, architect, developer…) with planning documents and a fast lane for small work.
- **Parallel-agent runners** such as [Orca](https://github.com/stablyai/orca) or
  [Claude Squad](https://github.com/smtg-ai/claude-squad): run many agents in their own worktrees;
  they bring the workspaces, not a method. swfactory manages its own worktrees and terminals, and
  optionally integrates with Orca when it is running.
- **Autonomous software factories** such as [Symphony](https://github.com/openai/symphony)
  (OpenAI): an orchestrator gives each ticket on a project board to an agent that works it to the
  end in its own workspace, aiming to run unattended. swfactory is a software factory too, but it
  keeps you at the approval (and the merge by default), and you steer it from its own live board
  (with an optional Autopilot mode).
- **Team workspaces for agents** such as [Multica](https://github.com/multica-ai/multica): a shared
  board where a team assigns issues to named agents across many CLIs (31 today), with a lead agent
  that splits goals into issues, scheduled jobs, chat, run logs and cost per run; a Go server with
  PostgreSQL, in their cloud or self-hosted, plus a daemon on each machine that runs the agents. It
  is built for several people sharing agents; its own README suggests a local tool for one developer
  running a few agents. swfactory is that local tool for one person: no server or database, its
  state in the repository, and "done" means a design you approved, every criterion proven on the
  final commit, an independent review and a merged pull request.
- **[Topping Out](https://github.com/kaithoughtarchitect/toppingout)**: the closest project to
  swfactory we know, "a spec-driven software factory for Claude Code, Codex and Antigravity". You
  talk to one bot in Orca, the Superintendent: it turns a measurable goal into a board of jobs and
  runs them one after the other. A job has a master builder (one strong model plans and builds) or a
  foreman that plans and checks and a faster or cheaper builder that writes the code. It asks you
  only what is yours to decide, and nothing merges before a model from another company has
  inspected it. Each requirement gets its evidence in an acceptance ledger, the merged tree must be
  the reviewed one, and it adds rehearsals (trying the product as a user would, before the merge)
  and spending limits. Its site teaches the method in eight lessons. Without Orca it runs in an
  ordinary agent session, but you carry each order to the builder by hand, and unattended runs need
  Orca. swfactory differs in four ways: it runs in any terminal, with Orca optional; you drive it
  from its own live board, where you approve, start and merge (on your phone too), over a CLI that
  keeps the state in the repository; it builds several tasks at once, one worktree each, where Topping
  Out does one job at a time (two lanes on two machines are optional and not yet tried on a real
  project); and each criterion's proof is recorded with the commit it ran on. Both let you keep the
  merge or hand it over. What Topping Out does better: one chat to run a whole goal, the split
  between an expensive model and a cheap one, and a site that teaches the method.

## What swfactory adds

swfactory focuses on what happens between your approval and the merge:

| | swfactory |
|---|---|
| Design before code | `design.md` with context, scope, acceptance criteria (each with how it is checked) and tasks |
| Human approval | Recorded only from your explicit message naming the change or the board's **Approve** click; editing the design afterwards invalidates it |
| Isolated work | One workspace, branch and lead agent per task, several tasks in parallel |
| Proof | The project's checks and every acceptance criterion run and recorded as evidence on the final commit |
| Review | One independent review of conformance and quality, optionally by a different agent than the builder |
| Control room | A live board: turn ideas into designs, approve, send to To do, start and merge tasks, and see what each task needs; answers go in the agent terminal, recovery from chat or the CLI |
| Memory | Decisions, agreements and pitfalls kept in `AGENTS.md` and `docs/`, checked mechanically |
| Self-improvement | `/factory-improve` reads past task sessions to propose evidence-backed changes to the method |

## Trade-offs

- **It is heavier.** Designs, evidence and independent reviews cost time and tokens. That is the
  point for changes that matter; for small ones, use `/factory-quick`.
- **It supports Claude Code, Codex, Antigravity and Grok Build.** Skill packs and spec tools install
  with one command and support many more agents.
- **It does not replace a spec tool or a skill pack.** You can draft the spec with the tool you
  like, then turn it into a swfactory design for approval, isolated building, proof and review,
  or keep a coding-style skill pack active inside each task.

## When to choose what

- You want the agent to code more carefully, one session at a time → a skill pack such as
  Superpowers.
- You mainly want good specs before coding → Spec Kit or OpenSpec.
- You want to give one bot in Orca a measurable goal and let it run the jobs one by one, with a
  planner and a cheaper builder and another company's model inspecting every merge → Topping Out.
- A team shares agents and wants one hosted or self-hosted board, with roles and chat integrations
  → Multica.
- You lead several agents on a real codebase and want "done" to mean approved, proven and
  reviewed, with a record you can audit → swfactory.
