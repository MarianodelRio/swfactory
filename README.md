# swfactory

[![PyPI](https://img.shields.io/pypi/v/swfactory?cacheSeconds=3600)](https://pypi.org/project/swfactory/)
[![CI](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml/badge.svg)](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)

Build software with coding agents (Claude Code and Codex) on Orca, following a method. You design
and approve a change. Agents then build each task in its own workspace, prove every acceptance
criterion and get the work reviewed. You merge. What was learned stays in the project's memory.

![How a change flows through swfactory](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/flow.svg)

## Install

You need Git, a local Orca 1.4.229+ with Claude Code and/or Codex, and [uv](https://docs.astral.sh/uv/). [`gh`](https://cli.github.com/) is optional and is
used to open PRs.

```bash
uv tool install swfactory
swfactory install-skill
```

To upgrade, run `uv tool upgrade swfactory && swfactory install-skill`, then run `/factory-init` in
each repository.

## Quick start

In a Claude Code or Codex terminal in Orca, at the root of your repository:

```text
/factory-init                                  # prepare the repo (one plan, one confirmation)
/factory-design add weekly recurrence to bookings
apruebo CHG-1                                  # only your explicit words approve a design
/factory-build CHG-1.1 con claude, revisa claude
/factory-board                                 # watch it live
```

The task ends as a PR with its evidence, ready for you to merge. For a small change with no design,
use `/factory-quick fix the typo in the login page`. You can talk to the agent in Spanish or English.
Everything written to the repository is in English.

## Skills

| | |
|---|---|
| `/factory-init` | Prepare or update a repository |
| `/factory-design` | Design a change, with acceptance criteria and tasks, for your approval |
| `/factory-build` | Build approved tasks in their own Orca workspaces |
| `/factory-quick` | A small change, without a design |
| `/factory-status` | How everything is going: notes, pauses, recovery, sync, cleanup |
| `/factory-board` | The live kanban board |
| `/factory-deploy` | Check readiness and queue a review-gated deploy |
| `/factory-swarm` | Fan research or a review out to parallel subagents |
| `/factory-improve` | Evidence-based improvements to swfactory itself |
| `/factory-help` | How it all works and what to do next |

## Learn more

- [User guide](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide.md): every step,
  task states, configuration, safety rules, troubleshooting and current limits.
- [Changelog](https://github.com/MarianodelRio/swfactory/blob/main/CHANGELOG.md) ·
  [Contributing](https://github.com/MarianodelRio/swfactory/blob/main/CONTRIBUTING.md) ·
  [MIT license](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)
