# AGENTS.md

## Project

swfactory is a local software factory for coding agents (Claude Code, Codex, Antigravity, Grok Build), in any
terminal or in Orca: agent skills, a live board in the browser and the `swfactory` CLI underneath, to design, approve,
implement, review and publish with recorded evidence. This repository is swfactory's own source. It is not developed with swfactory itself: changes go through ordinary
branches and pull requests (see Workflow and `docs/decisions/0001-maintain-with-pull-requests.md`).

## Repository map

- `src/swfactory/` — the CLI (`cli/`), the board server (`board/`), and their logic grouped by layer
  (`core/`, `domain/`, `adapters/`, `store/`, `app/`, `supervisor/`, `board/`, `cli/`; see `docs/architecture.md`).
- `src/swfactory/templates/` — shipped skills (`skills/factory-*`), agent role prompts (`roles/`),
  file templates (`design/`, `docs/`), and Codex rules (`codex/`) installed into other repos by
  `/factory-init`, internal prompt templates (`prompts/`, not installed by `/factory-init`), and the board
  page (`board/page.html`, `styles.css`, `js/*.js`, and `i18n/*.json`, joined by `board/template.py`) that
  `board/server.py` serves.
- `tests/` — pytest, one file per module/feature; `tests/fixtures/` holds sample transcripts.
- `docs/` — product, architecture, conventions, decisions, user guide, internals, releasing
  (index in `docs/index.md`).
- `.github/` — CI, release and pull-request-title workflows, the checks they run
  (`.github/scripts/pr_checks.py`), issue forms and the pull request template.

## Commands

- Setup: `uv sync`
- Test: `SWFACTORY_ORCA=/nonexistent/orca uv run pytest -q -o addopts= <files>` (targeted), `SWFACTORY_ORCA=/nonexistent/orca uv run pytest -q -o addopts= -m unit` (fast local safety net when shared code changes); the full suite runs in CI
- Lint: `uv run ruff check .`
- Typecheck: `uv run mypy src`
- Build: `uv build`
- Install the command from this checkout: `uv tool install --reinstall . && swfactory install-skill`

## Critical rules

- Change `.factory/state/` only through the `swfactory` CLI — never hand-edit task state.
- Every write goes through `redact_secrets` (except the private `runs/<id>.prompt` side file, deleted when the launcher reads it, and the run's control token); never log or print raw session/task content unmasked.
- `adapters/git.py`/`adapters/github.py`/`adapters/orca.py` are the only modules that run `git`/`gh`/`orca`, and `adapters/terminals.py`
  the only one that runs terminal programs (wt, gnome-terminal, osascript, xdotool...); always with argument
  lists, never a shell string, and `orca`/`gh` always with `--json`.
- `supervisor/launcher.py` is the only module that runs agent programs (`claude`, `codex`, `agy`, `grok`), and `store/runs.py` the
  only one that writes `.factory/state/runs/`; `adapters/agents/` only builds their command lines and hook settings.
- The public interface under semver is: `swfactory` commands and their `--json` output, files
  under `.factory/` (`schema_version`), and skills' names/triggers — see `CHANGELOG.md`.
- A skill, role or prompt template change bumps its `@N` `factory-template` mark (CI checks it).
- Never push a version tag without the maintainer's explicit OK (see `docs/releasing.md`).

## Maintaining

If the person asks you to lead (research, design, run other agents, review and land their work),
follow [`docs/maintaining.md`](docs/maintaining.md). If you were given an assignment, you are a
worker: follow it and the shared rules it starts with.

## Workflow (everyone, maintainer included)

- Every change is a branch and a pull request to `main`; nothing is pushed to `main` directly, and
  PRs are squash-merged by the maintainer. Never force-push a shared branch.
- One concern per PR. A bug or feature has an issue first; chores (docs, tests, CI) may go straight
  to a PR. Link the issue with exactly `Closes #N` so merging closes it.
- Branch `<type>/<issue>-<slug>`; PR title `type(area): summary` (Conventional Commits), since it
  becomes the squash commit — see `docs/conventions.md` § Commits and branches.
- Follow `.github/PULL_REQUEST_TEMPLATE.md`: what and why, and how it was verified — each
  acceptance criterion of the issue or design with the test, command or check that proves it.
- Before proposing a PR: touched tests (and `-m unit` for shared changes), lint and typecheck pass locally, while CI runs the full suite; a `changes/` fragment for user-visible
  changes (see `docs/maintaining.md`); docs updated where behavior changed.
- PRs are reviewed for conformance (does it solve the issue, follow the design, stay in scope, prove
  each criterion?) and quality (correctness, tests that would catch a regression, the critical rules
  above).
- Agent-written work: name the agent and model in the PR description and add an
  `Assisted-by: <tool> (<model>)` commit trailer.
- More: `CONTRIBUTING.md`, `docs/conventions.md`, and the user guide in `docs/guide.md`.
