# Conventions

## Code

- Lines wrap at 120 chars (`ruff`), `mypy` strict on `src/`. No logic in `cli/` — `cli/dispatch.py` and
  `cli/*.py` only wire argparse to the other modules.
- `adapters/git.py`/`adapters/github.py`/`adapters/orca.py` are the only modules allowed to shell out to `git`/`gh`/`orca`, and `adapters/terminals.py` to
  terminal programs (wt, gnome-terminal, osascript, xdotool...).
- `supervisor/launcher.py` is the only module that runs agent programs (`claude`, `codex`, `agy`, `grok`); `adapters/agents/commands.py` builds
  their command lines and `store/runs.py` is the only writer of `.factory/state/runs/`.
- Every value written to `.factory/state/` goes through `redact_secrets` (`core/output.py`), except the
  private `runs/<id>.prompt` side file (deleted as soon as the launcher reads it) and the run's random
  control token.
- Platform code (`core/system.py`): calls to OS-only APIs must check `sys.platform` directly (so `mypy`
  narrows on them); use `system.WINDOWS` only for behaviour that tests may emulate on another platform.
  When touching platform-specific code, run `uv run mypy --platform win32 src` and
  `uv run mypy --platform darwin src`.

## Tests

- One test file per module/feature under `tests/`; fixtures (sample Claude/Codex transcripts) in
  `tests/fixtures/`.
- `tests/test_release.py` checks that `CHANGELOG.md` has a section for the version in `pyproject.toml`.
- `tests/test_structure.py` enforces repository boundaries with `ast`: process-spawning allow-list
  (`PROCESS_ALLOWLIST`, `FORMAT_ONLY`) and `git`/`gh`/`orca` command literals (`CLI_LITERAL_ALLOWLIST`),
  layer direction (`LAYERS` from `core` = 0 to `entry` = 8: imports only point downward or sideways, no
  upward edges, checked by `test_every_module_has_a_layer`), `test_pilot_safety_boundaries` (pinning
  `app/pilot/pilot.py` imports and actions), no new import cycles or cross-module private accesses (shrink-only allow-lists), no new
  provider literals outside `adapters/agents/` (`ALLOWED_PROVIDER_LITERALS`), and a per-file line-count
  ratchet (`DEFAULT_SRC_MAX_LINES = 800`, `DEFAULT_TEST_MAX_LINES = 1000`, shrink-only `SIZE_LIMITS`).
  Regenerate shrink-only allow-lists with `uv run python tests/test_structure.py --write`.
- `tests/test_prompt_snapshots.py` pins rendered reviewer prompts and short agent messages; regenerate its
  fixtures with `uv run python tests/test_prompt_snapshots.py --write`.

## How to add an agent provider

1. Subclass `AgentProvider` in `src/swfactory/adapters/agents/<name>.py` (it must not import modules above
   `adapters` in the layer map, which `tests/test_structure.py` checks);
   override only the methods and attributes that differ from the base defaults.
2. Register an instance in `PROVIDERS` in `src/swfactory/adapters/agents/__init__.py`
   (`config.AGENT_NAMES`, `config.AGENT_PROGRAMS`, and `names.NAMES` read from it).
3. Keep provider-specific logic and literals inside `src/swfactory/adapters/agents/`;
   `tests/test_structure.py` (`ALLOWED_PROVIDER_LITERALS`) rejects provider literals in core modules.
4. Add golden tests in `tests/test_provider_golden.py` (launch/resume argv, hook settings, `init` plan,
   trust edits) and run `tests/test_provider_contract.py` so every registered provider satisfies the contract.

## How to add a terminal opener

1. Subclass `TerminalOpener` in `src/swfactory/adapters/terminals.py` (the only module allowed to run terminal programs,
   see `PROCESS_ALLOWLIST` in `tests/test_structure.py`), setting non-empty `name` and `label`, implementing `available()` and `open()`, and
   overriding `require()`, `focus()`, `close()`, `opened_message()`, or `conversation_message()` only where needed.
2. Register the class in `NAMED` in `src/swfactory/adapters/hosts.py` (`store/config.py`, `app/report.py`, and `app/agents/spawn.py` read from it;
   keep `AUTO_FIRST` unchanged unless it should take precedence under `[terminal] open = "auto"`).
3. Add unit tests (e.g., in `tests/test_terminals.py`, guarding any new external program in `tests/conftest.py`) and
   run `tests/test_hosts.py` and `tests/test_host_contract.py`.

## How to add a workspace host

1. Subclass `WorkspaceHost` (`src/swfactory/adapters/workspace_host.py`), setting a unique non-empty `name` and overriding
   `usable()` plus only the host methods (`register_repo()`, `update_card()`, `link_pull_request()`, `open_url()`, `accounts()`) it
   supports.
2. Register an instance in `HOSTS` in `src/swfactory/adapters/hosts.py`.
3. Run `tests/test_hosts.py` and `tests/test_host_contract.py` so the registry and base defaults satisfy the contract.

## How to add a command

1. Define a `Command` (and any `Group`) in the matching `src/swfactory/cli/<group>.py` module with a
   thin handler (keep heavy imports lazy inside the handler) and `examples` (the first entry is the
   minimal valid argv after the command name).
2. Declare options and positionals with `arg(...)` or `OneOf(...)`, and cross-flag checks with
   `Rule(wrong, message)`.
3. Set `compact=Compact(...)` for the default projection, `markdown=...` (with
   `markdown_unless_full=True` when `--full` should bypass it) or `line=...` for human output, and
   `output="exit_code"` or `"silent"` when the command does not emit data.
4. Register top-level `Command` / `Group` entries in `REGISTRY` in `src/swfactory/cli/registry.py`
   (or inside the parent `Group.commands`); the position in `REGISTRY` sets the `--help` order.
5. Add a wiring call in `tests/test_interface_golden.py` (`WIRING_CALLS`, plus `EXTRA_SHAPED` if it
   has custom output) and regenerate `tests/fixtures/interface/*.json` with
   `uv run python tests/test_interface_golden.py --write`.

## Commits and branches

- Every change is a branch and a pull request to `main`, squash-merged by the maintainer; `main` is
  never pushed to directly and shared branches are never force-pushed. See `AGENTS.md` § Workflow.
- Types, shared by branches and pull request titles: `feat`, `fix`, `docs`, `test`, `refactor`,
  `perf`, `build`, `ci`, `chore`, `release`.
- Branch names: `<type>/<issue>-<short-kebab-words>`, or `<type>/<short-kebab-words>` without an
  issue (`fix/21-drawer-status`, `docs/release-flow`). A convention, not checked: a contributor's
  fork branch can be named freely.
- Pull request titles follow Conventional Commits, `type(area): summary` — areas such as `board`,
  `cli`, `skills`, `init`, `review`, `docs`, `ci` — with `!` before the colon for a breaking change
  (`fix(board): show the task status once in the drawer`, `feat(cli)!: …`). The title becomes the
  squash commit on `main`; the "Pull request title" check enforces the form.
- A pull request that only moves code (no behaviour change; `uv run scripts/dev.py moved --from ... --to ...`
  checks top-level ASTs) gets its squash commit added to `.git-blame-ignore-revs` afterwards, so `git blame`
  and GitHub skip the move (`git config blame.ignoreRevsFile .git-blame-ignore-revs` for local use).
- Commit messages on a branch: English, imperative; they end up in the squash commit's body.
  Agent-written commits end with `Assisted-by: <tool> (<model>)`.
- CI on pull requests also checks that every changed skill, role or prompt template bumps its `@N` mark
  (`templates/prompts/*.md` carry `factory-template: prompts/<name>@N` marks, and a file under a skill's
  folder counts as that skill's `SKILL.md`) and that the package builds with every template.
- Releases go through a `release/X.Y.Z` pull request; the tag `vX.Y.Z` is pushed only after it is
  merged and never without the person's explicit OK (`docs/releasing.md`).

## Board texts

The board UI renders in the repository's configured language (`[language] artifacts`, resolved via
`languages.board_language` in `src/swfactory/core/languages.py`). English is the default and uses the key
text directly; translations live in `src/swfactory/templates/board/i18n/<code>.json` (flat sorted JSON
objects with `{name}` placeholders, or `{"one": ..., "other": ...}` objects for plurals; `en.json`
holds only plural/context entries).

- **Add a text**: wrap visible JS strings in `tr("...")` (or `trn("...", count, params)` for plurals,
  `trErr(code, fallback)` for error codes, and `data-i18n*` attributes in `templates/board/page.html`),
  or `say("...", **params)` from `core/languages.py` for card and agent texts built in Python,
  then add the translation to every non-English catalog in `templates/board/i18n/`.
  `tests/test_board_i18n.py` fails on missing/stale keys, mismatched placeholders, or unwrapped
  capitalised UI literals.
- **Add a language**: add a `Language` entry to `LANGUAGES` in `src/swfactory/core/languages.py` and create
  `src/swfactory/templates/board/i18n/<code>.json` with all extracted keys. `tests/test_board_i18n.py`
  enforces that every `LANGUAGES` entry has its catalog file and every key matches.

## Known pitfalls

- Codex's reasoning content is usually encrypted and its session schema drifts across `codex-cli`
  versions — `app/improve/improve.py` treats a missing/unrecognized field as a coverage gap, never as zero.
  (2026-10-28, CHG around `/factory-improve`)
- When agents run long commands (large test runs such as `-m unit` or full-suite checks during large refactors, or builds), they use their client's background mechanism and wait
  for the single result instead of polling the output; the lead's rule is in
  `templates/skills/factory-build/references/lead.md` § "Verify".
