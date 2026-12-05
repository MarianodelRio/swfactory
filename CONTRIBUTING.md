# Contributing

swfactory is developed directly on `main`. `AGENTS.md` has the critical rules, and `docs/` explains
the architecture and the conventions.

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

## Changes and releases

Every user-visible change goes in [CHANGELOG.md](CHANGELOG.md). [docs/releasing.md](docs/releasing.md)
explains how to publish a version.
