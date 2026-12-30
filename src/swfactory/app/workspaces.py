"""Task workspaces: Git worktrees that swfactory itself creates, fills, prepares and removes.

Uses `adapters/git.py` for Git; the one thing here that runs through a shell is a configured setup or archive
hook (`run_hook`): POSIX `/bin/sh -c <command>`, Windows `cmd.exe /d /s /c "<command>"`.
Orca, when used, only shows the worktrees (see `adapters/orca.py`).

Where: `<repo>-worktrees/<name>` next to the main checkout, or under `[workspace] root` (relative to the
main checkout, or absolute). The branch is named like the workspace.

Hooks (`[workspace] setup` / `archive`, else the scripts of the repo's `orca.yaml`) get the environment
Orca gives its own hooks (`ORCA_ROOT_PATH`: the main checkout, `ORCA_WORKTREE_PATH`: the workspace) and the
same under `SWFACTORY_ROOT_PATH` / `SWFACTORY_WORKTREE_PATH`, plus `SWFACTORY_WORKSPACE_NAME` and
`SWFACTORY_BRANCH`.

Raises FactoryError with these codes:
- base_branch_unknown (EXIT_PRECONDITION): no base branch is configured, `origin/HEAD` has none and there
  is no `main` or `master`.
- workspace_exists (EXIT_PRECONDITION): the folder of a new workspace is already there.
- Whatever `adapters/git.py` raises (git_failed ...) when Git refuses to create or remove the worktree.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

from swfactory.adapters import git
from swfactory.app.init import facts
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError, redact_secrets
from swfactory.store import paths, workspace_numbers

ARCHIVE_TIMEOUT = 120  # seconds, as Orca gives its archive hook
SETUP_TIMEOUT = 30 * 60  # seconds, for a setup hook swfactory waits for
OUTPUT_CHARS = 3000


def base_branch(main: Path, configured: str | None = None) -> str:
    """The base branch: `[git] base`, else the branch `origin/HEAD` points to, else `main` or `master`."""
    if configured and configured.strip():
        return _branch_name(configured.strip())
    if head := git.remote_head(main):
        return head
    for name in ("main", "master"):
        if git.ref_exists(f"refs/heads/{name}", main) or git.ref_exists(f"refs/remotes/origin/{name}", main):
            return name
    raise FactoryError("base_branch_unknown", "the base branch is not known: `[git] base` is not set, the remote "
                       "has no default branch and there is no `main` or `master`", EXIT_PRECONDITION,
                       next="set `base = \"<branch>\"` under [git] in .factory/config.toml (or run /factory-init)")


def _branch_name(ref: str) -> str:
    for pattern in (r"^refs/remotes/[^/]+/", r"^refs/heads/", r"^origin/"):
        ref = re.sub(pattern, "", ref)
    return ref


def root(main: Path, cfg: dict[str, Any]) -> Path:
    """The folder the workspaces of `main` live in."""
    configured = (cfg.get("workspace") or {}).get("root")
    if configured:
        place = Path(configured)
        return place if place.is_absolute() else main / place
    return main.parent / f"{main.name}-worktrees"


def create(name: str, start_ref: str, main: Path, cfg: dict[str, Any], branch: str | None = None) -> dict[str, str]:
    """A new workspace: a worktree on a new branch `branch or name` from `start_ref`, with the
    `[workspace] copy` files in it. `{"path", "branch"}`."""
    branch_name = branch or name
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or ".." in name:
        raise FactoryError("workspace_name_invalid", f"{name!r} is not a safe workspace name", EXIT_PRECONDITION)
    folder = root(main, cfg)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder.resolve() / name
    if path.parent != folder.resolve():
        raise FactoryError("workspace_name_invalid", f"{name!r} is not a safe workspace name", EXIT_PRECONDITION)
    if path.exists():
        raise FactoryError("workspace_exists", f"{path} already exists", EXIT_PRECONDITION,
                           next="remove that folder (or `git worktree remove` it) and claim again")
    git.worktree_add(path, branch_name, start_ref, main)
    try:
        copy_files(main, path, cfg["workspace"]["copy"])
    except BaseException:  # the worktree was made for nothing
        with contextlib.suppress(FactoryError):
            git.worktree_remove(path, main, True)
        with contextlib.suppress(FactoryError):
            if git.ref_exists(f"refs/heads/{branch_name}", main):
                git.delete_branch(branch_name, main)
        raise
    return {"path": str(path), "branch": branch_name}


def run_archive(main: Path, path: Path, branch: str, cfg: Mapping[str, Any],
                task_id: str) -> HookResult | None:
    """Run the `archive` hook in the workspace about to be removed; None when there is no hook."""
    command = hook(main, dict(cfg), "archive")
    if not command:
        return None
    return run_hook(command, path, hook_env(main, path, branch, cfg, task_id), ARCHIVE_TIMEOUT)


def remove(path: Path, main: Path, force: bool = False) -> None:
    """Remove the worktree at `path`; Git refuses one with uncommitted files unless `force`. A folder
    that is already gone is only forgotten."""
    if path.is_dir():
        with contextlib.suppress(OSError):  # Windows cannot remove the folder a process is in
            if Path.cwd().resolve().is_relative_to(path.resolve()):
                os.chdir(main)
        git.worktree_remove(path, main, force)
    else:
        git.run(["worktree", "prune"], main)


def path_of(workspace: Mapping[str, Any]) -> Path:
    """The folder of a task record's `workspace`: its `path`, or, in a record from before 4.0, the part
    of its Orca id (`<repo id>::<path>`) after the `::`. KeyError when it has neither."""
    if workspace.get("path"):
        return Path(str(workspace["path"]))
    _, separator, path = str(workspace.get("orca_id", "")).partition("::")
    if not separator or not path:
        raise KeyError("the workspace has no path")
    return Path(path)


def exists(path: Path) -> bool:
    """Whether `path` is a checkout (the folder is there and has its `.git`)."""
    return path.is_dir() and (path / ".git").exists()


def copy_files(main: Path, target: Path, patterns: list[str]) -> list[str]:
    """Copy the files `patterns` (globs relative to `main`) match that `target` lacks; the paths copied.
    Missing files are ignored; symbolic links, folders and anything that resolves outside `main` are not
    copied, and a file that cannot be copied is skipped."""
    base = main.resolve()
    inside = target.resolve()
    copied: list[str] = []
    for pattern in patterns:
        if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            continue  # a pattern is relative to the main checkout and never leaves it
        for found in sorted(base.glob(pattern)):
            relative = found.relative_to(base)
            destination = inside / relative
            try:
                if (found.is_symlink() or not found.is_file() or not found.resolve().is_relative_to(base)
                        or ".git" in relative.parts or not destination.resolve().is_relative_to(inside)
                        or destination.exists()):
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(found, destination)
            except OSError:
                continue
            copied.append(relative.as_posix())
    return copied


def same_folder(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def setup_lock(path: Path) -> Path:
    """The lock file that makes one setup hook at a time run in the workspace at `path` (nothing reads it)."""
    key = hashlib.sha1(os.path.normcase(os.path.abspath(path)).encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"swfactory-setup-{key}.lock"


def hook(main: Path, cfg: dict[str, Any], kind: str) -> str | None:
    """The command of the `setup` or `archive` hook: `[workspace]`'s, else the repo's `orca.yaml`."""
    configured = (cfg.get("workspace") or {}).get(kind)
    return configured or facts.worktree_scripts(main).get(kind)


def workspace_env(main: Path, path: Path, cfg: Mapping[str, Any] | None = None,
                  task_id: str | None = None) -> dict[str, str]:
    """The workspace number, ID, port base, and resolved `[workspace.env]` for `path` (empty for `main`)."""
    if same_folder(path, main) or not exists(path):
        return {}
    ws_cfg = (cfg or {}).get("workspace") or {}
    entry = workspace_numbers.ensure(
        paths.state_dir(main),
        main,
        path,
        task_id=task_id,
        port_base=ws_cfg.get("port_base"),
    )
    if entry is None:
        return {}
    return workspace_numbers.env(entry, ws_cfg.get("env"))


def hook_env(main: Path, path: Path, branch: str, cfg: Mapping[str, Any] | None = None,
             task_id: str | None = None) -> dict[str, str]:
    """What a hook gets in its environment, besides the person's own."""
    values = {"ROOT_PATH": str(main), "WORKTREE_PATH": str(path)}
    env = {f"{prefix}_{key}": value for key, value in values.items() for prefix in ("ORCA", "SWFACTORY")}
    ws_env = workspace_env(main, path, cfg, task_id=task_id)
    return {**env, **ws_env, "SWFACTORY_WORKSPACE_NAME": path.name, "SWFACTORY_BRANCH": branch}


def shell_command(command: str) -> list[str] | str:
    """`command` (only ever a configured setup or archive hook, never anything swfactory builds) ready for
    `subprocess` through the system shell: an argument list on POSIX. On Windows it is the one place that
    passes a command line string instead of a list: `cmd.exe` parses its own command line, and a list would
    have the hook's quotes escaped as C programs read them, which cmd does not undo."""
    if system.WINDOWS:
        return f'"{os.environ.get("COMSPEC") or "cmd.exe"}" /d /s /c "{command}"'
    return ["/bin/sh", "-c", command]


class HookResult(NamedTuple):
    exit_code: int | None  # None: it did not end in time
    output: str  # masked, the end of it


def run_hook(command: str, cwd: Path, env: dict[str, str], timeout: float) -> HookResult:
    """Run a hook in `cwd` and wait up to `timeout` seconds; a hook that takes longer is killed."""
    try:
        process = subprocess.Popen(shell_command(command), cwd=cwd, env={**os.environ, **env},
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace", **system.own_group())
    except OSError as exc:
        return HookResult(127, redact_secrets(f"the hook could not be started: {exc}"))
    try:
        output, _ = process.communicate(timeout=timeout)
        code: int | None = process.returncode
    except subprocess.TimeoutExpired:
        system.kill_tree(process)
        output, _ = process.communicate()
        code = None
    except BaseException:
        system.kill_tree(process)
        raise
    return HookResult(code, redact_secrets(output or "")[-OUTPUT_CHARS:])
