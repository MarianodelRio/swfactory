"""`swfactory init --trial`: how a task's workspace will behave, tried in a throwaway one.

A workspace is created from the base branch as for a task (Orca runs the setup hook), the main
checkout's uncommitted changes are copied into it, `[verify] ready` and every check run there, and
it is removed. Nothing is recorded.

Orca does not say how a setup hook ended. It runs in a terminal of the new workspace, so an `echo
...$?` typed there while it runs is answered by the shell with the hook's exit status.
"""

from __future__ import annotations

import re
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from swfactory import config, git, orca, runner, system
from swfactory.output import EXIT_PRECONDITION, FactoryError, mask_secrets

NAME_PREFIX = "swfactory-trial-"
SECONDS_PER_MINUTE = 60.0
READY_MINUTES = 2  # `[verify] ready` has a fixed limit
TERMINAL_WAIT_SECONDS = 30.0  # for the setup hook's terminal to show up
SETUP_POLL_SECONDS = 1.0
OUTPUT_CHARS = 3000
SETUP_LINES = 40
SETUP_MARKER = "swfactory-setup"
# `$?` is a number in a POSIX shell and True or False in PowerShell.
SETUP_STATUS = re.compile(rf"^{SETUP_MARKER}=(\d+|True|False)\s*$")
ORCA_YAML = ("orca.yaml", "orca.yml")


def run_trial(main_checkout: Path, timeout_minutes: int | None = None) -> tuple[dict[str, Any], list[str]]:
    """Try the setup and the checks of `main_checkout`'s config in a throwaway workspace, which is
    always removed. A failed check is data; `timeout_minutes` replaces every check's own limit."""
    path = main_checkout / ".factory" / "config.toml"
    if not path.is_file():
        raise FactoryError("config_missing", f"there is no {path}: run /factory-init first", EXIT_PRECONDITION,
                           next="/factory-init")
    cfg = config.load_config(path)
    if not cfg["checks"]:
        raise FactoryError("checks_missing", "no checks are configured in .factory/config.toml", EXIT_PRECONDITION,
                           next="add them under [checks] in .factory/config.toml")
    orca.check(cfg["orca"]["min_version"])
    base = orca.base_branch(main_checkout)
    pending = [p for p in git.pending_paths(main_checkout)
               if not p.startswith(".factory/state/") and p not in git.LOCAL_FILES]
    warnings = _base_warnings(main_checkout, base, pending)
    name = f"{NAME_PREFIX}{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"

    with system.exit_on_termination():
        try:
            workspace = orca.create_workspace(name, git.base_ref(base, main_checkout), main_checkout)
        except BaseException:
            _discard_partial(name, main_checkout)
            raise
        try:
            root = Path(workspace["path"])
            # Wait for the hook (the committed one) before copying, so it never sees half the changes.
            setup = _follow_setup(workspace["id"], root, timeout_minutes or cfg["verify"]["timeout_minutes"],
                                  warnings)
            copied = _copy(pending, main_checkout, root, warnings)
            ready, checks = _run_checks(cfg, root, timeout_minutes)
        finally:
            warnings += _remove(name, workspace, main_checkout)

    passed = (setup["status"] != "failed" and (ready is None or ready["status"] == "passed")
              and all(check["status"] == "passed" for check in checks.values()))
    return {"workspace": name, "setup": setup, "copied": copied, "ready": ready, "checks": checks,
            "passed": passed}, warnings


def _base_warnings(main_checkout: Path, base: str, pending: list[str]) -> list[str]:
    warnings = []
    branch = git.current_branch(main_checkout)
    if branch != base:
        warnings.append(f"the main checkout is on {branch or 'a detached HEAD'}, not {base}: the trial starts "
                        "from the base branch and only its uncommitted changes are copied")
    if any(p in ORCA_YAML for p in pending):
        warnings.append("orca.yaml has uncommitted changes: the new setup hook only runs once committed")
    return warnings


def _follow_setup(workspace_id: str, root: Path, minutes: int, warnings: list[str]) -> dict[str, Any]:
    """How the workspace's setup hook ended: `ran`, `failed` (with the end of its output), `none`
    (the workspace has no hook) or `unknown` (its terminal could not be followed)."""
    # Orca writes the hook's runner script in the worktree's Git folder when it runs one.
    if not list(git.git_path("orca", root).glob("setup-runner*")):
        return {"status": "none"}
    _announce("trial: waiting for the setup hook")
    started = time.monotonic()
    try:
        handle = _setup_terminal(workspace_id)
        if handle:
            orca.send_text(handle, f'echo "{SETUP_MARKER}=$?"')
            lines: list[str] = []
            while time.monotonic() - started < minutes * SECONDS_PER_MINUTE:
                lines = orca.terminal_lines(handle)
                for number, line in enumerate(lines):
                    if found := SETUP_STATUS.match(line):
                        if found[1] in ("0", "True"):
                            return {"status": "ran"}
                        return {"status": "failed", "output": _setup_output(lines[:number])}
                time.sleep(SETUP_POLL_SECONDS)
            late = f"the setup hook did not finish in {minutes} minute{'s' if minutes != 1 else ''}"
            return {"status": "failed", "output": f"{_setup_output(lines)}\n{late}"}
        reason = "its terminal was not found"
    except (FactoryError, KeyError, TypeError) as exc:
        reason = exc.message if isinstance(exc, FactoryError) else "Orca answered in an unexpected format"
    warnings.append(mask_secrets(f"the setup hook could not be followed ({reason}): the checks may have run "
                                 "before it finished"))
    return {"status": "unknown"}


def _setup_terminal(workspace_id: str) -> str | None:
    """The workspace terminal running the setup runner; Orca may take a moment to open it."""
    deadline = time.monotonic() + TERMINAL_WAIT_SECONDS
    while True:
        for handle in orca.terminals(workspace_id):
            if "setup-runner" in "".join(orca.terminal_lines(handle)):
                return handle
        if time.monotonic() >= deadline:
            return None
        time.sleep(SETUP_POLL_SECONDS)


def _setup_output(lines: list[str]) -> str:
    kept = [line for line in lines if SETUP_MARKER not in line]
    return mask_secrets("\n".join(kept[-SETUP_LINES:]))[-OUTPUT_CHARS:]


def _copy(pending: list[str], source: Path, target: Path, warnings: list[str]) -> list[str]:
    """Make `target` match `source` in each pending path (copied, or removed when deleted); the
    paths done."""
    done = []
    for path in pending:
        origin, copy = source / path, target / path
        if origin.is_dir() and not origin.is_symlink():  # a submodule or a nested repository
            warnings.append(f"{path} is a folder of its own (submodule or nested repository): not copied")
            continue
        if copy.is_symlink() or copy.is_file():
            copy.unlink()
        if origin.is_symlink() or origin.is_file():
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origin, copy, follow_symlinks=False)
        done.append(path)
    return done


def _run_checks(cfg: dict[str, Any], root: Path,
                timeout_minutes: int | None) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    """`[verify] ready`, then every check, `ci = true` ones included. When `ready` fails the checks
    are not run, as in `task verify`."""
    results: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="swfactory-trial-", ignore_cleanup_errors=True) as folder:
        ready = None
        if command := cfg["verify"].get("ready"):
            ready = _execute("ready", command, root, Path(folder) / "ready.txt", READY_MINUTES)
        for number, (name, check) in enumerate(cfg["checks"].items(), start=1):
            if ready and ready["status"] != "passed":
                entry = {"command": mask_secrets(check["command"]), "status": "not_run", "seconds": 0.0,
                         "output": "the environment is not ready (`[verify] ready` failed)"}
            else:
                minutes = timeout_minutes or check.get("timeout_minutes") or cfg["verify"]["timeout_minutes"]
                entry = _execute(name, check, root, Path(folder) / f"check-{number}.txt", minutes)
            results[name] = {**entry, "ci": bool(check.get("ci"))}
    return ready, results


def _execute(name: str, check: config.Check, root: Path, log: Path, minutes: int) -> dict[str, Any]:
    _announce(f"trial: running {name} (output: {log})")
    started = time.monotonic()
    done = runner.run(check["command"], root, check["cwd"], log, minutes)
    return {"command": mask_secrets(check["command"]), "status": "timed_out" if done.timed_out else done.status,
            "seconds": round(time.monotonic() - started, 1),
            "output": "" if done.status == "passed" else done.output[-OUTPUT_CHARS:]}


def _announce(line: str) -> None:
    print(mask_secrets(line), file=sys.stderr, flush=True)


def _remove(name: str, workspace: dict[str, str], main_checkout: Path) -> list[str]:
    """Remove the throwaway workspace and its branch; what could not be removed is a warning."""
    warnings = []
    try:
        if orca.remove_workspace(workspace["id"], allow_failed_hook=True, force=True):
            warnings.append("the archive hook failed and was ignored: what it should have removed may be "
                            "left behind")
        if git.ref_exists(f"refs/heads/{workspace['branch']}", main_checkout):
            git.delete_branch(workspace["branch"], main_checkout)
    except FactoryError as exc:
        warnings.append(mask_secrets(f"the trial workspace {name} was not removed, remove it in Orca: "
                                     f"{exc.message}"))
    return warnings


def _discard_partial(name: str, main_checkout: Path) -> None:
    """After a creation that failed, remove the workspace if Orca made it anyway."""
    for path in git.worktree_paths(main_checkout):
        if path.name != name:
            continue
        branch = git.current_branch(path)
        try:
            workspace = {"id": orca.workspace_id_at(path), "branch": branch}
        except (FactoryError, KeyError, TypeError):
            _announce(f"trial: {name} was left behind; remove it in Orca")
            return
        for warning in _remove(name, workspace, main_checkout):
            _announce(f"trial: {warning}")
