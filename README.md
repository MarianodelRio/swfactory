# swfactory

[![PyPI](https://img.shields.io/pypi/v/swfactory?cacheSeconds=3600)](https://pypi.org/project/swfactory/)
[![CI](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml/badge.svg)](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)

**Coding agents that design before they code, prove what they built, and never merge without you.**

Built for a developer who leads a team of agents on a real codebase, at any stage of its life:

- **Starting from scratch.** It sets up the docs, checks and memory your agents will rely on.
- **A project in progress.** It adapts to your stack and conventions, and migrates the workflow
  you already have.
- **Live in production.** Sensitive areas need their own approval, designs plan for rollback,
  and nothing is ever deployed behind your back.

![The swfactory board: every task of every change, with its acceptance criteria and reviews](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board.png)

## Why

Coding agents write code fast, but "done" often just means "it compiled". swfactory gives Claude
Code and Codex a method. You design and approve every change. Each task is built in its own
workspace. A task reaches a PR only once every acceptance criterion has evidence and the reviews
have passed.

- **You stay in control.** Nothing is approved or merged without your explicit words.
- **Parallel without collisions.** Every task gets its own Orca workspace, branch and agent.
- **"Done" means proven.** Tests, checks and reviews all pass on the final commit.
- **Your project learns.** Decisions and pitfalls are kept in `AGENTS.md` and `docs/`.
- **Plain files, no lock-in.** Everything is readable Markdown, YAML and TOML in your repository.
- **Works on Linux, macOS and Windows** with Claude Code or Codex, on a local Orca.

## Get started

```bash
uv tool install swfactory && swfactory install-skill
```

Then, in an agent terminal at the root of your repository:

```text
/factory-init                        # prepare the repo
/factory-design <what you want>      # design a change; approve it with "approve CHG-1"
/factory-build CHG-1.1               # an agent builds it in its own workspace
/factory-board                       # watch everything live
```

The [user guide](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide.md) covers
requirements, every skill, configuration, safety rules and current limits.
