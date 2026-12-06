# swfactory

[![PyPI](https://img.shields.io/pypi/v/swfactory?cacheSeconds=3600)](https://pypi.org/project/swfactory/)
[![CI](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml/badge.svg)](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)

**Coding agents that design before they code, prove what they built, and never merge without you.**

swfactory is a Python CLI and a set of Agent Skills for Claude Code and Codex. It runs every
change through the same workflow: **design → your approval → build in an isolated workspace →
verify each acceptance criterion with recorded evidence → independent review → pull request.**

![The swfactory board: plan features in one tab, follow every task and agent in the other](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board.gif)

## Why

Coding agents write code fast, but "done" often just means "it compiled". swfactory gives them a
method and keeps the record:

- **You stay in control.** A design is approved only by your explicit words, and nothing is merged
  behind your back.
- **"Done" means proven.** A task reaches a PR only when every acceptance criterion has evidence,
  the checks pass and the reviews passed on the final commit.
- **Parallel without collisions.** Every task gets its own workspace, branch and agent; a live board
  shows them all.
- **Your project learns.** Decisions and pitfalls are kept in `AGENTS.md` and `docs/`, so the next
  agent starts where the last one stopped.
- **Plain files, no lock-in.** Designs, task state and evidence are readable Markdown, YAML and
  TOML in your repository.

It fits a project at any stage: from scratch (it sets up the docs, checks and memory agents rely
on), in progress (it adapts to your stack and migrates the workflow you have), or live in
production (sensitive areas need their own approval, and it never deploys behind your back).

## Requirements

Git, [uv](https://docs.astral.sh/uv/), [Claude Code](https://claude.com/claude-code) and/or
[Codex](https://developers.openai.com/codex), and [Orca](https://github.com/stablyai/orca) 1.4.229
or later running locally — a free, open-source desktop app that gives each task its own worktree,
terminal and agent. [`gh`](https://cli.github.com/) is optional, to open pull requests. Linux,
macOS and Windows.

## Get started

```bash
uv tool install swfactory && swfactory install-skill
```

Then, in a Claude Code or Codex terminal in Orca, at the root of your repository:

```text
/factory-init                        # prepare the repo: one plan, one confirmation, backups
/factory-design <what you want>      # the agent researches and writes a design with acceptance criteria
approve CHG-1                        # only your explicit words approve a design
/factory-build CHG-1.1               # an agent builds the task in its own workspace, proves it, gets it reviewed
/factory-board                       # watch everything live
```

The task ends as a pull request with its evidence, ready for you to merge. For a small change
without a design, use `/factory-quick fix the typo in the login page`. You can talk to the agents in
English or Spanish; everything written to the repository is in English.

### Install with your agent

Paste this into Claude Code or Codex, at the root of your repository:

```text
Install swfactory (https://github.com/MarianodelRio/swfactory) for this repository:
1. Run `uv tool install swfactory && swfactory install-skill` (if uv is missing, tell me how to
   install it and stop; if `swfactory` is not found afterwards, run `uv tool update-shell`).
2. Run `swfactory doctor` and explain what it reports, including how to fix any problem.
3. If doctor reports no problems (warnings are fine), run /factory-init and show me its plan; if
   the skill is not available yet, tell me to restart this session. Do not apply the plan until
   I confirm.
Never approve a design or merge anything on my behalf.
```

## The board

`/factory-board` opens a live board of the repository, in two tabs. **Planning** holds your ideas
and every change as a feature, with its design, its approval and its tasks. **Development** is a
kanban of the tasks being built, who builds each one, their acceptance criteria, reviews and pull
requests, and a *Needs you* strip for whatever is waiting on you.

| Planning | Development |
|---|---|
| ![Planning tab: ideas, features grouped by area, a design awaiting approval with its proposed tasks](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board-planning.png) | ![Development tab: tasks in To do, In progress, In review and Done, with a Needs you strip](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board-development.png) |

## Skills

| Skill | What it does |
|---|---|
| `/factory-init` | Prepare or update a repository |
| `/factory-design` | Design a change, with acceptance criteria and tasks, for your approval |
| `/factory-build` | Build approved tasks, each in its own workspace |
| `/factory-quick` | A small change, without a design |
| `/factory-status` | How everything is going: notes, pauses, recovery, sync, cleanup |
| `/factory-board` | The live board: Planning and Development tabs |
| `/factory-deploy` | Check readiness and queue a review-gated deploy |
| `/factory-swarm` | Fan research or a review out to parallel subagents |
| `/factory-improve` | Evidence-based improvements to swfactory itself, from past sessions |
| `/factory-help` | How it all works and what to do next |

## How it compares

Spec-driven tools such as [Spec Kit](https://github.com/github/spec-kit) and
[OpenSpec](https://github.com/Fission-AI/OpenSpec) focus on writing the spec; skill packs such as
[Superpowers](https://github.com/obra/superpowers) focus on how the agent writes code. swfactory
focuses on what happens between your approval and the merge: isolated tasks, recorded evidence per
acceptance criterion, independent reviews (optionally by a different agent) and a board to follow
it all. It is heavier than a skill pack, by design: use `/factory-quick` for small changes. See the
[comparison](https://github.com/MarianodelRio/swfactory/blob/main/docs/comparison.md).

## FAQ

**Do I need Orca?** Today, yes: Orca creates each task's workspace and launches its agents. Making
it optional (plain git worktrees, tmux or your own terminal) is on the roadmap.

**Does it send my code anywhere?** No. swfactory runs locally and keeps everything in your
repository; your code goes only where your agents and your Git remote already send it.

**Can it merge or deploy by itself?** It never deploys or force-pushes. It merges only when you
chose it (`integrate: merge` in the design or in `.factory/config.toml`, or *Merge* in
`/factory-quick`); otherwise it opens a pull request for you.

**Does it work on an existing repository?** Yes. `/factory-init` analyses the repository, respects
your docs and conventions, and shows one plan before changing anything (with backups).

**How much does it cost in tokens?** More than a bare agent session on the same task: designs,
verification and independent reviews take extra turns. That is the trade for evidence; small
changes can skip it with `/factory-quick`.

**Which agents and platforms are verified?** Claude Code on Linux is used daily. Codex support is
implemented but not yet checked on a real machine, and macOS and Windows pass the CI but have not
been used with a real Orca yet — see the
[current limits](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide/limits.md). Reports
are very welcome.

## Learn more

- [User guide](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide.md) — every step,
  task states, configuration, safety rules and troubleshooting.
- [Changelog](https://github.com/MarianodelRio/swfactory/blob/main/CHANGELOG.md) ·
  [Contributing](https://github.com/MarianodelRio/swfactory/blob/main/CONTRIBUTING.md) ·
  [MIT license](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)
