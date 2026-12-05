<!-- factory-template: docs/conventions.md@2 -->
# Conventions

## Code

- Lines wrap at 120 chars (`ruff`), `mypy` strict on `src/`. No logic in `cli.py` — it only wires
  argparse to the other modules.
- `git.py`/`orca.py` are the only modules allowed to shell out to `git`/`gh`/`orca`.
- Every value written to `.factory/state/` goes through `mask_secrets` (`output.py`).

## Tests

- One test file per module/feature under `tests/`; fixtures (sample Claude/Codex transcripts) in
  `tests/fixtures/`.
- `tests/test_release.py` checks `pyproject.toml` and `uv.lock` agree on version.

## Commits and branches

- Work happens directly on `main` (this repo has no `/factory-build` loop on itself).
- Push `main` to `origin` after each commit (no force push).
- Releases: bump `pyproject.toml`, add the `CHANGELOG.md` section, `uv lock`, commit, wait for CI,
  then tag `vX.Y.Z` and push the tag — never without the person's explicit OK (`docs/releasing.md`).

## Known pitfalls

- Codex's reasoning content is usually encrypted and its session schema drifts across `codex-cli`
  versions — `improve.py` treats a missing/unrecognized field as a coverage gap, never as zero.
  (2026-10-28, CHG around `/factory-improve`)
- Agents run long commands (full suite, builds) in the background and poll only a completion
  sentinel and the log's tail, never the whole log; the single source for how is the lead flow,
  `templates/skills/factory-build/references/lead.md` § "Long commands and shared environments".
