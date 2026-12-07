<!-- factory-template: docs/AGENTS.md@2 -->
# AGENTS.md

## Project

swfactory is a method and CLI for building software with coding agents (Claude Code, Codex) on
Orca: design, approve, implement, review and publish with recorded evidence. This repository is
swfactory's own source — its skills, roles and CLI are developed here directly on `main`, not
through its own `/factory-build` (there is no meta-loop).

## Repository map

- `src/swfactory/` — the CLI and its logic (one module per concern; see `docs/architecture.md`).
- `src/swfactory/templates/` — shipped skills (`skills/factory-*`), agent role prompts (`roles/`),
  and file templates (`design/`, `board/`) installed into other repos by `/factory-init`.
- `tests/` — pytest, one file per module/feature; `tests/fixtures/` holds sample transcripts.
- `docs/` — product, architecture, conventions, working agreements, decisions, user guide, releasing.

## Commands

- Install: `uv tool install --reinstall . && swfactory install-skill`
- Test: `uv run pytest`
- Lint: `uv run ruff check .`
- Typecheck: `uv run mypy src`
- Build: `uv build` (ask before adding a dedicated check command)

## Critical rules

- Change `.factory/state/` only through the `swfactory` CLI — never hand-edit task state.
- Every write goes through `mask_secrets`; never log or print raw session/task content unmasked.
- `git.py`/`orca.py` are the only modules that run `git`/`gh`/`orca`; always with argument lists,
  never a shell string, and `orca`/`gh` always with `--json`.
- The public interface under semver is: `swfactory` commands and their `--json` output, files
  under `.factory/` (`schema_version`), and skills' names/triggers — see `CHANGELOG.md`.
- A skill or role template change bumps its `@N` `factory-template` mark.
- Never push a version tag without the person's explicit OK (see `docs/releasing.md`).

See `docs/product.md`, `docs/architecture.md`, `docs/conventions.md`, `docs/working-agreements.md`,
and the user guide, an index of short pages, in `docs/guide.md`.

## Contributing (for agents working on a contribution)

- Run `uv run pytest`, `uv run ruff check .` and `uv run mypy src` before proposing a PR.
- A skill or role template change bumps its `@N` `factory-template` mark.
- Don't hand-edit `.factory/state/`; use the `swfactory` CLI.
- Name the agent and model in the PR description and add an `Assisted-by: <tool> (<model>)` commit trailer.
- Features need an issue first.
- See `CONTRIBUTING.md`.
