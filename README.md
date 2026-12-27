<div align="center">

<img src="https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/logo.svg" alt="" width="72" height="72">

<h1 align="center">swfactory</h1>

**A local software factory for your coding agents**

[![Claude Code](https://img.shields.io/badge/Claude_Code-D97757?style=for-the-badge&logo=claude&logoColor=white)](https://claude.com/claude-code)
[![Codex](https://img.shields.io/badge/Codex-FFFFFF?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjIgMiAxMiAxMiIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjMjEyMDFDIiBzdHJva2Utd2lkdGg9IjEuOCIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNNC41IDUuNSA3IDhsLTIuNSAyLjVNOC41IDEwLjVoMyIvPjwvc3ZnPg%3D%3D)](https://developers.openai.com/codex)
[![Antigravity](https://img.shields.io/badge/Antigravity-4285F4?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0id2hpdGUiPjxwYXRoIGQ9Ik0yMS43NTEgMjIuNjA3YzEuMzQgMS4wMDUgMy4zNS4zMzUgMS41MDgtMS41MDhDMTcuNzMgMTUuNzQgMTguOTA0IDEgMTIuMDM3IDEgNS4xNyAxIDYuMzQyIDE1Ljc0LjgxNSAyMS4xYy0yLjAxIDIuMDA5LjE2NyAyLjUxMSAxLjUwNyAxLjUwNiA1LjE5Mi0zLjUxNyA0Ljg1Ny05LjcxNCA5LjcxNS05LjcxNCA0Ljg1NyAwIDQuNTIyIDYuMTk3IDkuNzE0IDkuNzE1eiIvPjwvc3ZnPg%3D%3D)](https://antigravity.google/)

[![PyPI](https://img.shields.io/pypi/v/swfactory?cacheSeconds=3600)](https://pypi.org/project/swfactory/)
[![CI](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml/badge.svg)](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml)
[![Linux, macOS and Windows](https://img.shields.io/badge/Linux_%7C_macOS_%7C_Windows-lightgrey)](https://github.com/MarianodelRio/swfactory#getting-started)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)

⭐ If swfactory is useful to you, a star helps others find it.

</div>

You approve the design; the agents build it task by task, test it and review it; and you merge.

Nothing is approved without you, and nothing is merged without you unless you turn on automatic
merging, for one task or for the repository.

![A feature from idea to merge on the swfactory board: write an idea, design it, approve, start, review, merge](https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board-tour.gif)

See [the life of a change](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide/concepts.md#the-life-of-a-change) for the full flow.

## Getting started

You need Python 3.11+, Git 2.31+, [uv](https://docs.astral.sh/uv/), and
at least one agent: [Claude Code](https://claude.com/claude-code),
[Codex](https://developers.openai.com/codex) or [Antigravity](https://antigravity.google/).
[`gh`](https://cli.github.com/) is optional, to open pull requests.

1. **Install** (once per machine):

   ```bash
   uv tool install swfactory && swfactory install-skill
   ```

2. **Prepare the repository.** In a session of your agent at its root, run `/factory-init`.
   It shows one plan and applies it after you confirm.
3. **Open the board** with `/factory-board`.
4. **Write an idea** in Planning and press **Design**; pick the agent. It turns the idea into a
   design with acceptance criteria, split into tasks. If it needs you, the row lights up, says
   what it wants, and gives you a button to open its terminal.
5. **Read the design's summary and press Approve.** Not right? **Request changes**, item by
   item, or **Reject** it.
6. **Send a task to To do and press Start** in Development. Choose who implements and who
   reviews. Each task gets its own branch and workspace, and each agent opens in a terminal: in
   [Orca](https://github.com/stablyai/orca) if you use it, else in your system's. If the lead
   needs you, its card lights up with what it wants and a button to open its terminal.
7. The task moves through In progress and In review, where another agent reviews it, then is
   **Ready to merge** with its pull request and its evidence. Merge the PR and the card moves
   to Done.

Switch **Execution mode** to **Pilot** to start, resume and open PRs for To do tasks on its own, or **Autopilot** to merge them too.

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
