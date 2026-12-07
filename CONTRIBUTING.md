# Contributing

Thanks for helping. swfactory is a Python CLI plus agent skills. `AGENTS.md` has the critical
rules, and `docs/` explains the architecture and the conventions.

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

After changing `src/`, reinstall the command and the global skill with
`uv tool install --reinstall . && swfactory install-skill`.

## Where to start

Look for the `good first issue` label. For a feature, open an issue first so we can agree on the
idea before you spend time on it. The [roadmap](ROADMAP.md) shows where the project is heading.

## Contributing a skill or role prompt (no Python needed)

Skills and role prompts live in `src/swfactory/templates/`. When you change one, bump the
`<!-- factory-template: ...@N -->` mark at its top: installed copies use it to update. In the PR,
say how you tried the change with an agent. Then run:

```bash
uv run pytest tests/test_skills.py tests/test_templates.py
```

## Pull requests

Keep them small, with one concern each. Add a [CHANGELOG.md](CHANGELOG.md) line for any
user-visible change. The maintainer commits directly to `main` as the only reviewer; contributors
open PRs from a fork, and CI plus review are the gate.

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
