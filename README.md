# swfactory

[![PyPI](https://img.shields.io/pypi/v/swfactory?cacheSeconds=3600)](https://pypi.org/project/swfactory/)
[![CI](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml/badge.svg)](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)

**A local software factory for Claude Code, Codex and Antigravity.** You approve the design, the agents build it
task by task, test it and review it, and you merge.

Nothing is approved without you, and nothing is merged without you unless you turn on automatic
merging, for one task or for the repository.

![A feature from idea to merge on the swfactory board](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board-tour.gif)

## Getting started

You need Python 3.11+, Git, [uv](https://docs.astral.sh/uv/), and
at least one agent: [Claude Code](https://claude.com/claude-code),
[Codex](https://developers.openai.com/codex) or [Antigravity](https://antigravity.google/).
[`gh`](https://cli.github.com/) is optional, to open pull requests.

> Working without Orca and with Antigravity is on `main` and comes with the next release: version
> 3.5.0 still needs Orca 1.4.244+.

1. **Install** (once per machine):

   ```bash
   uv tool install swfactory && swfactory install-skill
   ```

2. **Prepare the repository.** In a session of your agent at its root, run `/factory-init`.
   It shows one plan and applies it after you confirm.
3. **Open the board** with `/factory-board`.
4. **Write an idea** in Planning and press **Design**. An agent turns it into a design with
   acceptance criteria, split into tasks (three, in the example).
5. **Read the design and press Approve.**
6. **Send a task to To do and press Start** in Development. Choose who implements and who
   reviews. Each task gets its own branch and workspace, and each agent opens in a terminal: in
   [Orca](https://github.com/stablyai/orca) if you use it, else in your system's.
7. The task moves through In progress and In review, then lands in **Needs you** with its pull
   request and its evidence. Open the PR and merge it.

The board runs only on your machine (`127.0.0.1`). You can also do every step in the terminal with
the skills.

For a small change without a design, use `/factory-quick fix the typo in the login page`.

Want your agent to do the install? See [Install with your agent](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide/getting-started.md#install-with-your-agent).
All skills are listed in [Skills](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide/getting-started.md#skills).

## Learn more

[User guide](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide.md) ·
[How it compares](https://github.com/MarianodelRio/swfactory/blob/main/docs/comparison.md) · [FAQ](https://github.com/MarianodelRio/swfactory/blob/main/docs/faq.md) ·
[Changelog](https://github.com/MarianodelRio/swfactory/blob/main/CHANGELOG.md) · [Roadmap](https://github.com/MarianodelRio/swfactory/blob/main/ROADMAP.md) ·
[Contributing](https://github.com/MarianodelRio/swfactory/blob/main/CONTRIBUTING.md) · [MIT license](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)
