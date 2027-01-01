<div align="center">

<img src="https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/logo.svg" alt="" width="72" height="72">

<h1 align="center">swfactory</h1>

**The local software factory for coding agents.**<br>
They run on their own; you see the proof before anything merges.

[![Claude Code](https://img.shields.io/badge/Claude_Code-D97757?style=for-the-badge&logo=claude&logoColor=white)](https://claude.com/claude-code)
[![Codex](https://img.shields.io/badge/Codex-FFFFFF?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjIgMiAxMiAxMiIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjMjEyMDFDIiBzdHJva2Utd2lkdGg9IjEuOCIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNNC41IDUuNSA3IDhsLTIuNSAyLjVNOC41IDEwLjVoMyIvPjwvc3ZnPg%3D%3D)](https://developers.openai.com/codex)
[![Antigravity](https://img.shields.io/badge/Antigravity-4285F4?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0id2hpdGUiPjxwYXRoIGQ9Ik0yMS43NTEgMjIuNjA3YzEuMzQgMS4wMDUgMy4zNS4zMzUgMS41MDgtMS41MDhDMTcuNzMgMTUuNzQgMTguOTA0IDEgMTIuMDM3IDEgNS4xNyAxIDYuMzQyIDE1Ljc0LjgxNSAyMS4xYy0yLjAxIDIuMDA5LjE2NyAyLjUxMSAxLjUwNyAxLjUwNiA1LjE5Mi0zLjUxNyA0Ljg1Ny05LjcxNCA5LjcxNS05LjcxNCA0Ljg1NyAwIDQuNTIyIDYuMTk3IDkuNzE0IDkuNzE1eiIvPjwvc3ZnPg%3D%3D)](https://antigravity.google/)

[![PyPI](https://img.shields.io/pypi/v/swfactory?cacheSeconds=3600)](https://pypi.org/project/swfactory/)
[![CI](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml/badge.svg)](https://github.com/MarianodelRio/swfactory/actions/workflows/ci.yml)
[![Linux, macOS and Windows](https://img.shields.io/badge/Linux_%7C_macOS_%7C_Windows-lightgrey)](https://github.com/MarianodelRio/swfactory#getting-started)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/MarianodelRio/swfactory/blob/main/LICENSE)

⭐ If swfactory is useful to you, a star helps others find it.

</div>

Agents say *done*. swfactory makes them show it. You approve each design; the agents build it task
by task in their own branches, test it, review each other's work and open a pull request with the
evidence for every acceptance criterion.

- **Autonomy you choose.** In **Copilot** you start each task and ask to merge it; in **Autopilot** the
  factory starts tasks, resumes them after a usage limit, fixes a red CI once and merges them on its own.
- **Proof, not promises.** Each acceptance criterion comes with the test or command that shows it.
  Nothing is approved without you, and nothing is merged without you unless you turn on Autopilot.
- **Local and yours.** Runs on your machine with the agents you already use (Claude Code, Codex or
  Antigravity), in any terminal or in Orca, followed from a live board.

<!-- The board tour (docs/assets/board-tour.mp4, from scripts/dev/board_tour.py), uploaded on github.com:
     GitHub plays a github.com/user-attachments link on its own line; PyPI shows it as a link. -->
https://github.com/user-attachments/assets/4ec98e09-9fd7-4848-8899-03001b528145

On your phone, the same board:

<img src="https://raw.githubusercontent.com/MarianodelRio/swfactory/main/docs/assets/board-phone.png" alt="The swfactory board on a phone, with a task open" width="260">

## Getting started

You need Python 3.11+ (or [uv](https://docs.astral.sh/uv/), which provides it), Git 2.31+, and
at least one agent: [Claude Code](https://claude.com/claude-code),
[Codex](https://developers.openai.com/codex) or [Antigravity](https://antigravity.google/).
[`gh`](https://cli.github.com/) is optional, to open pull requests.

1. **Install** (once per machine):

   ```bash
   uv tool install swfactory && swfactory install-skill
   ```

2. **Prepare the repository.** In a session of your agent at its root, run `/factory-init`.
   It shows one plan and applies it after you confirm.
3. **Open the board** with `/factory-board`, write an idea in Planning and press **Design**.
   Approve the design, press **Send to To do**, press **Start** on a task in Development, and
   merge its pull request when it is **Ready to merge**. [The life of a change](https://github.com/MarianodelRio/swfactory/blob/main/docs/guide/concepts.md#the-life-of-a-change) walks through every step.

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
