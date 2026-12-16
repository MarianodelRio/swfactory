# swfactory

[![PyPI](https://img.shields.io/pypi/v/swfactory?cacheSeconds=3600)](https://pypi.org/project/swfactory/)
[![CI](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml/badge.svg)](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)

**A local software factory for coding agents.** Agents design before they code, prove what they
built, and never merge without you — and you run it all from a live board.

swfactory runs every change through the same workflow, for Claude Code and Codex: **design → your
approval → build in an isolated workspace → verify each acceptance criterion with recorded
evidence → independent review → pull request.** It is one system with three parts:

- **Skills** (`/factory-*`) — how the agents work: they design, build and review.
- **The board** — your control room in the browser: plan, approve, start and follow every task.
- **The `swfactory` CLI** — the engine underneath: task state, checks and evidence.

![The swfactory board: plan features in one tab, follow every task and agent in the other](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board.gif)

## The board: your control room

![Planning tab: ideas, features and their phases](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board-planning.png)

![Development tab: a kanban of tasks with "Needs you" on top](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board-development.png)

- **From idea to approved design.** Write an idea, click **Design** to open an agent on it, read
  the design and **Approve** it from the board.
- **Start picks the agent.** **Start** asks which agent implements and which reviews, creates the task's own
  workspace and launches the agent there.
- **"Needs you" on top.** Questions from blocked agents, work ready to merge and anything that
  changed under you. **Request changes** sends your feedback back to the same task and PR.
- **On a phone too.** Up to 600 px wide it is one column, a task opens as a bottom sheet, and
  desktop-only actions are hidden. `swfactory board snapshot board.html` writes the current board as
  a single file to keep or share.
- **Local only.** It opens in Orca or in any browser on your machine, and listens on `127.0.0.1`
  only. See [the board](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide/board.md).

## Why

- **You stay in control.** Designs are approved only by your explicit words; nothing is merged
  behind your back.
- **"Done" means proven.** A task reaches a PR only when every acceptance criterion has evidence
  and the checks and reviews passed on the final commit.
- **One screen for everything.** Every feature, task and agent, live on the board.
- **Parallel without collisions.** Each task gets its own workspace, branch and agent.
- **Your project learns.** Decisions and pitfalls stay in `AGENTS.md` and `docs/`, in plain files.

## Get started

You need Python 3.11+, Git, [uv](https://docs.astral.sh/uv/), and [Claude Code](https://claude.com/claude-code)
and/or [Codex](https://developers.openai.com/codex). [`gh`](https://cli.github.com/) is optional, to open
pull requests, and [Orca](https://github.com/stablyai/orca) is optional, for an integrated desktop experience.

> Working without Orca is on `main` and comes with the next release: version 3.5.0 still needs Orca 1.4.244+.

```bash
uv tool install swfactory && swfactory install-skill
```

Then, in a Claude Code or Codex session at the root of your repository:

```text
/factory-init                        # prepare the repo: one plan, one confirmation, backups
/factory-design <what you want>      # a design with acceptance criteria and tasks
approve CHG-1                        # only your explicit words approve a design
/factory-build CHG-1.1               # built in its own workspace, proven and reviewed
/factory-board                       # watch everything live
```

You can keep going in the terminal, or open the board and do the rest from there: approve designs,
start tasks, answer agents and request changes. The task ends as a pull request with its evidence,
ready for you to merge. For a small change, use
`/factory-quick fix the typo in the login page`. Talk to the agents in English or Spanish.

<details>
<summary><b>Install with your agent</b></summary>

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

</details>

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

## Learn more

- [User guide](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide.md) — every step,
  task states, configuration, safety rules and troubleshooting.
- [How it compares](https://github.com/MarianodelRio/swfactory/blob/main/docs/comparison.md) with
  Spec Kit, OpenSpec, Superpowers and others · [FAQ](https://github.com/MarianodelRio/swfactory/blob/main/docs/faq.md)
- [Changelog](https://github.com/MarianodelRio/swfactory/blob/main/CHANGELOG.md) ·
  [Roadmap](https://github.com/MarianodelRio/swfactory/blob/main/ROADMAP.md) ·
  [Contributing](https://github.com/MarianodelRio/swfactory/blob/main/CONTRIBUTING.md) ·
  [MIT license](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)
