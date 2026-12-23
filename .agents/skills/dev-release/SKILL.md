---
name: dev-release
description: Prepare a swfactory release branch and PR, or tag and monitor the PyPI release workflow after the maintainer's explicit OK. Use for "/dev-release", "/dev-release patch|minor|major", or "/dev-release tag".
---

# /dev-release

Maintainer tool for the swfactory repository (`AGENTS.md`, `docs/maintaining.md`, `docs/releasing.md`). English only.

**A version on PyPI can never be re-uploaded, even after deletion.** Every check below must pass before proceeding; on any failure, stop and report. Ask before committing, and **never create or push a tag without explicit OK** for that exact tag and commit.

Two parts: **prepare** (`/dev-release [patch|minor|major]`) and **tag** (`/dev-release tag`, after the release PR is merged).

## Prepare

1. **Main checkout, clean and current**: on `main`, `git status --porcelain` empty, `git fetch --tags origin`, `main` equal to `origin/main`.
2. **CI green on HEAD**: `gh run list --workflow ci.yml --branch main --limit 5 --json headSha,status,conclusion` shows a completed `success` run for `git rev-parse HEAD`.
3. **Versions agree**: last tag (`git describe --tags --abbrev=0`), `pyproject.toml` version, and newest `## [X.Y.Z]` in `CHANGELOG.md` match.
4. **Something to release**: `## [Unreleased]` in `CHANGELOG.md` (and any `changes/*.md` fragments) has entries. List them alongside `git log --oneline <tag>..HEAD` and flag user-visible commits without entries.
5. **Open PRs**: list them and ask whether any should land first.
6. **Propose bump** from two sources that must agree:
   - changelog entries: `major` if public interface breaks (`AGENTS.md`), `minor` for `Added` or behavior changes, `patch` for only `Fixed`.
   - squash commits since `<tag>` (`git log --format=%s <tag>..HEAD`): `type!:` → major, `feat` → minor, else patch. Flag mismatches or missing entries.
   Check `git diff <tag>..HEAD -- src/swfactory/templates` and `python3 .github/scripts/pr_checks.py marks <tag>`; if skills/roles changed, include the upgrade note to run `/factory-init`. Wait for confirmation.
7. **Release branch** `release/X.Y.Z` from `main`: update `pyproject.toml` (`version = "X.Y.Z"`), run `uv lock`, update `CHANGELOG.md` (keep empty `## [Unreleased]`, add `## [X.Y.Z] - YYYY-MM-DD`, fold the `changes/` fragments in with `uv run scripts/dev.py changelog --write`, update compare links at bottom).
8. **Checks**: `uv run pytest`, `uv run ruff check .`, `uv run mypy src`, and `uv build --out-dir <scratch dir>` (verify wheel version is `X.Y.Z`).
9. **Ask before committing**: show diff and check results. On OK: commit `release: X.Y.Z`, push, and `gh pr create --base main --title "release: X.Y.Z"` with the version's CHANGELOG section as body.
10. **Stop** and remind: after squash-merging the PR, run `/dev-release tag`.

## Tag

1. **Release PR merged**: `gh pr list --state merged --head release/X.Y.Z`. In main checkout: `git switch main && git pull --ff-only`.
2. **Verify HEAD** (`<sha>` = `git rev-parse HEAD`): `pyproject.toml` and `CHANGELOG.md` show `X.Y.Z`; CI `success` for `<sha>`; `git tag -l vX.Y.Z` and `git ls-remote --tags origin vX.Y.Z` are empty; `https://pypi.org/pypi/swfactory/X.Y.Z/json` returns `404`.
3. **Explicit OK**: ask `"Create and push tag vX.Y.Z on <short sha> (<commit subject>)?"` and wait.
4. **Tag and push**: `git tag -a vX.Y.Z -m "swfactory X.Y.Z" <sha>` and `git push origin vX.Y.Z` (never `--tags`).
5. **Follow Release workflow**: `gh run list --workflow release.yml --limit 1`, then `gh run watch <id>`. When paused at `pypi`, give the run URL for **Approve and deploy**. On failure before PyPI, fix via new commit and (with OK) re-tag; if PyPI already has the version, release a new patch version.
6. **Verify**: PyPI JSON returns `200`; `gh release view vX.Y.Z` exists.
7. **Report** and remind: reinstall (`uv tool install --reinstall swfactory`), review `ROADMAP.md`, and delete local `release/X.Y.Z`.
