# Releasing

Releases are published by GitHub Actions (`.github/workflows/release.yml`) when a tag `vX.Y.Z` is
pushed: the CI runs again, then `swfactory` goes to PyPI and a GitHub release is created with the
notes of that version in `CHANGELOG.md`. No token is stored: PyPI trusts this workflow through
OIDC ("trusted publishing").

A version uploaded to PyPI can never be uploaded again, even after deleting it: check before
tagging, not after.

## Each release

1. **Check `main`**: clean and equal to `origin/main`, CI green for its latest commit on
   Linux, macOS and Windows (pull requests only run Linux), the last tag,
   `pyproject.toml` and the newest `CHANGELOG.md` section on the same version, and entries under
   `## [Unreleased]` (first join the `changes/` fragments: `uv run scripts/dev.py changelog --write`).
2. **Choose the version** from those entries: major if one breaks the public interface (below),
   minor for additions or behavior changes, patch for fixes only. Every changed skill, role or prompt
   template has its `@N` bumped; if skills or roles changed, the section tells people to run
   `/factory-init` after upgrading.
3. **Release pull request** from a `release/X.Y.Z` branch: set the version in `pyproject.toml`,
   run `uv lock`, move the `[Unreleased]` entries to `## [X.Y.Z] - YYYY-MM-DD` (keeping an empty
   `[Unreleased]`) and update the links at the bottom. `tests/test_release.py` checks that they
   agree; `uv build` must succeed. Wait for CI and squash-merge it.
4. **Tag the merged commit** — only with the maintainer's explicit OK, after checking that its CI
   passed and that the tag and the PyPI version do not exist yet:
   `git tag -a vX.Y.Z -m "swfactory X.Y.Z" <sha> && git push origin vX.Y.Z`.
5. **Approve the publish**: the "Release" workflow runs the CI again, builds, then waits at the
   `pypi` environment until the maintainer presses *Approve and deploy*; then it uploads to PyPI and
   creates the GitHub release with the notes of that version.
6. **Verify** the version on PyPI and the GitHub release, and review `ROADMAP.md`.

If the workflow fails before PyPI, fix it in a new PR and, with the maintainer's OK, delete and
re-create the tag. If PyPI already has the version, release a new patch version instead.

Versions follow semantic versioning. The public interface is the `swfactory` commands and their
`--json` output, the files under `.factory/` (`schema_version`) and the skills' names and
triggers. A change to a skill, role or prompt template also bumps the `@N` in its `factory-template` mark.

## One-time setup

1. **GitHub**: in the repository settings, create the environment `pypi` with the maintainer as
   required reviewer, so every publish waits for an approval.
2. **PyPI**: on <https://pypi.org/manage/account/publishing/>, add a *pending publisher*: project
   `swfactory`, owner `MarianodelRio`, repository `swfactory`, workflow `release.yml`,
   environment `pypi`. The first release creates the project.
