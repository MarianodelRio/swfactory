# Rules for every assignment (swfactory repository, Python, public; everything in English)

- Read `AGENTS.md` and `docs/conventions.md` first. Work only in this worktree (your current folder). Do not modify anything in your home folder (`~/.claude`, `~/.codex`, `~/.gemini`, `~/.config`).
- Do NOT commit, push, switch branches, use `gh`, or run `orca`. Leave the changes uncommitted: the lead reviews and commits.
- Never run the system `orca` binary (on Linux desktops it is a screen reader). Run tests as: `SWFACTORY_ORCA=/nonexistent/orca uv run pytest -q -o addopts= <files>`.
- Run only the test files you need (always pass `-o addopts=` to disable `-n auto` when multiple workers run in parallel), plus `uv run ruff check .` and `uv run mypy src`. When changing shared modules (`domain/`, `core/`, `store/`, `app/`), run `SWFACTORY_ORCA=/nonexistent/orca uv run pytest -q -o addopts= -m unit` as a fast local safety net; the full suite runs in CI.
- Tests first: write a test that fails with today's code, see it fail, then fix. Tests must work on Linux, macOS and Windows.
- Simple code, in the style around it; no speculative options, no migrations, no new dependencies. The `--json` output of commands is a public interface: only add keys, never remove or rename.
- If you change a skill or role template under `src/swfactory/templates`, bump its `@N` `factory-template` mark by one (once per branch).
- For a user-visible change add a fragment `changes/<issue>.<added|changed|fixed|removed>.md`: one line in plain words for a user, ending with `(#N)`; never edit `CHANGELOG.md`. Update `docs/` where the behaviour is described.
- No mention of private projects in code, tests or docs.
- End by writing `.dev/report.md` (short, with sections `## What and why`, `## Evidence per criterion`, `## Notes`: what changed and why (`file:line`), each criterion with the command/test and result, what you could not check, and any doubt). If the assignment turns out to be wrong, stop and say so instead of improvising.
