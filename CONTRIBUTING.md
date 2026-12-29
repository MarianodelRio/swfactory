# Contributing

Thanks for helping. swfactory is a local software factory for coding agents: agent skills, a live
board and the `swfactory` CLI underneath both. `AGENTS.md` has the critical rules, and `docs/`
explains the architecture and the conventions.

## Ways to help

- Report bugs: run `swfactory report` and paste its masked output into the bug form.
- Send a platform or agent test report with the "Tested on" issue form.
- Improve the docs.
- Improve skills and role prompts, which are plain Markdown.
- Fix or build things in the code.

## Setup

```bash
git clone https://github.com/MarianodelRio/swfactory && cd swfactory
uv sync                 # create the environment with dev tools
uv run pytest -q        # tests
uv run ruff check .     # lint
uv run mypy src         # typecheck
uv tool install .       # install the `swfactory` command from this checkout
```

While working, follow the 3-tier test loop:
- **Iterating (targeted):** run only what you touch (`SWFACTORY_ORCA=/nonexistent/orca uv run pytest -q -o addopts= tests/test_board.py`), or OS-dependent tests (`uv run pytest -m platform`).
- **Fast local safety net:** when touching shared code, run `SWFACTORY_ORCA=/nonexistent/orca uv run pytest -q -m unit` (with `-o addopts=` if parallel workers are running).
- **Full suite:** runs in CI on pull requests (Linux) and on pushes to `main` / releases (Linux, macOS, and Windows).

Tests are marked `unit`, `integration`, or `platform`. A new test module that exercises processes, paths, locks,
encodings or the Git/Orca/gh boundary goes in `PLATFORM_MODULES` (`tests/conftest.py`). The fake
`orca` and `gh` answer inside the test process; mark a test `real_fakes` to spawn them.

After changing `src/`, reinstall the command and the global skill with
`uv tool install --reinstall . && swfactory install-skill`.

## Where to start

Look for the `good first issue` label. For a feature, open an issue first so we can agree on the
idea before you spend time on it. The [roadmap](ROADMAP.md) shows where the project is heading.

## Contributing a skill or role prompt (no Python needed)

Skills and role prompts live in `src/swfactory/templates/`. When you change one, bump the
`<!-- factory-template: ...@N -->` mark at its top (for a file in a skill's folder, the mark of that
skill's `SKILL.md`): installed copies use it to update, and CI checks it. In the PR,
say how you tried the change with an agent. Then run:

```bash
uv run pytest tests/test_skills.py tests/test_templates.py
```

## Pull requests

Keep them small, with one concern each. For any user-visible change add a one-line fragment
`changes/<issue>.<added|changed|fixed|removed>.md`; the release joins them into
[CHANGELOG.md](CHANGELOG.md). Everyone works through pull requests, the maintainer included: contributors
from a fork, the maintainer from a branch. CI on Linux (the required checks) plus review are the gate; macOS and
Windows run on `main` and releases, and must be green before a release,
and the maintainer squash-merges.

- Title the PR `type(area): summary`, for example `fix(board): show the task status once in the
  drawer` or `test(board): cover the agent source indicators`. Types: `feat`, `fix`, `docs`, `test`,
  `refactor`, `perf`, `build`, `ci`, `chore`, `release`. The title becomes the commit on `main`, and a check
  enforces the form; if it fails, edit the title, no new commit needed.
- Link the issue with exactly `Closes #N` (GitHub does not link "Closes issue #N").
- Fill in the [pull request template](.github/PULL_REQUEST_TEMPLATE.md): what and why, and how you
  verified it — each acceptance criterion of the issue with the test or check that proves it.
- A first-time contributor's CI runs once the maintainer approves it; that is normal.

### What a review looks at

- **Conformance**: does it solve the issue, stay in its scope, and prove each acceptance criterion
  with a test that would fail if the behavior were wrong?
- **Quality**: correctness and edge cases (including macOS and Windows), meaningful tests, the
  simplest solution consistent with the code around it, and the critical rules in `AGENTS.md`.

## What to expect

This is a solo project built in volunteer time, so a slow reply is not a no. I aim to reply within
about 7 days, with no guarantees. If you have heard nothing after 14 days, ping once.

## AI-assisted contributions

Welcome: the project is built for agents. The rules:

- You must understand, have run, and be able to explain every line you submit.
- Name the tool and model in the PR description, and add an `Assisted-by: <tool> (<model>)` commit
  trailer. Trivial typo fixes are exempt.
- Only humans are listed as authors or co-authors of the contribution.
- Write the PR description yourself and keep it short, with how you tested.
- At most two open PRs at once.
- PRs that are unverified or unexplained may be closed.

## Security and conduct

Report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md). Everyone taking part
follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## Releases

[docs/releasing.md](docs/releasing.md) explains how to publish a version.
