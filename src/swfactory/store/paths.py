"""Where Factory keeps its files, the same from the main checkout and from any worktree.

Live state lives in the main checkout; versioned changes are read from the current checkout.
Nothing here creates directories. Raises the FactoryError codes of `swfactory.adapters.git`
(git_unavailable, not_a_git_repo, git_failed) and `state_unreachable` (EXIT_UNAVAILABLE): see `require_state`.
"""

from __future__ import annotations

import os
from pathlib import Path

from swfactory.adapters import git
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError


def repo_root(cwd: Path | None = None) -> Path:
    """Root of the current checkout (main or worktree)."""
    return git.toplevel(cwd)


_MAIN: dict[Path, Path] = {}  # the main checkout never changes, so ask git once per process and cwd


def main_checkout(cwd: Path | None = None) -> Path:
    """The main checkout of the clone: first entry of `git worktree list --porcelain`."""
    key = (cwd or Path.cwd()).resolve()
    if key not in _MAIN:
        _MAIN[key] = git.worktree_paths(cwd)[0]
    return _MAIN[key]


def state_dir(cwd: Path | None = None) -> Path:
    """Live state shared by every workspace: `<main_checkout>/.factory/state`."""
    return main_checkout(cwd) / ".factory" / "state"


def changes_dir(cwd: Path | None = None) -> Path:
    """Versioned change files of the current checkout: `<repo_root>/.factory/changes`."""
    return repo_root(cwd) / ".factory" / "changes"


def reports_dir(state: Path) -> Path:
    """Where reviewers save their reports: a folder every agent's sandbox can write, the same for all providers."""
    from swfactory.adapters.agents.base import SHARED_DIR  # here: the providers are not needed to find the state

    return state / SHARED_DIR / "reports"


def require_state(cwd: Path | None = None) -> None:
    """Fail clearly, with `state_unreachable`, when the command runs in a sandbox that only sees its workspace:
    this worktree uses swfactory, while the main checkout shows no configuration and cannot be written. A
    branch that brings swfactory to a repository for the first time is not that: its main checkout can."""
    main, root = main_checkout(cwd), repo_root(cwd)
    if ((main / ".factory" / "config.toml").is_file() or os.access(main, os.W_OK)
            or not (root / ".factory" / "config.toml").is_file()):
        return
    raise FactoryError(
        "state_unreachable",
        f"the state of swfactory in {main / '.factory'} cannot be seen from here: the command runs in a sandbox",
        EXIT_UNAVAILABLE,
        next="run swfactory, git commit and gh outside the sandbox (in Antigravity: BypassSandbox: true)")
