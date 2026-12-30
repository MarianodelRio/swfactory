"""`swfactory init --trial`: how a task's workspace will behave, tried in a throwaway one.

A workspace is created from the base branch (or the current worktree's HEAD when run from a linked
worktree), its setup hook runs, the checkout's uncommitted changes are copied into it, `[verify] ready`
and every check run there, its archive hook runs and it is removed. Only how it ended is recorded
(`store/trial.py`), so that `doctor` can warn; Orca is not needed.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from swfactory.adapters import git, runner
from swfactory.app import workspaces
from swfactory.app.init import facts
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError, redact_secrets
from swfactory.store import config, paths, workspace_numbers
from swfactory.store import trial as records

NAME_PREFIX = "swfactory-trial-"
SECONDS_PER_MINUTE = 60.0
READY_MINUTES = 2  # `[verify] ready` has a fixed limit
OUTPUT_CHARS = 3000
SAMPLE_INTERVAL = 0.2


def run_trial(checkout: Path, main_checkout: Path,
              timeout_minutes: int | None = None) -> tuple[dict[str, Any], list[str]]:
    """Try the setup and the checks of `checkout`'s config in a throwaway workspace, which is
    always removed. A failed check is data; `timeout_minutes` replaces every check's own limit."""
    path = checkout / ".factory" / "config.toml"
    if not path.is_file():
        raise FactoryError("config_missing", f"there is no {path}: run /factory-init first", EXIT_PRECONDITION,
                           next="/factory-init")
    cfg = config.load_config(path)
    if not cfg["checks"]:
        raise FactoryError("checks_missing", "no checks are configured in .factory/config.toml", EXIT_PRECONDITION,
                           next="add them under [checks] in .factory/config.toml")
    in_worktree = not workspaces.same_folder(checkout.resolve(), main_checkout.resolve())
    base = workspaces.base_branch(main_checkout, cfg["git"].get("base"))
    if in_worktree:
        branch: str | None = git.current_branch(checkout) or None
        commit = git.head(checkout)
        start_ref = commit or "HEAD"
    else:
        start_ref = git.base_ref(base, main_checkout)
        branch = start_ref
        commit = git.commit_of(start_ref, main_checkout)
    pending = [p for p in git.pending_paths(checkout)
               if not p.startswith(".factory/state/") and p not in git.LOCAL_FILES]
    warnings = _base_warnings(main_checkout, base, in_worktree)
    name = f"{NAME_PREFIX}{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    digest = _digest(checkout, cfg)

    with system.exit_on_termination():
        try:
            workspace = workspaces.create(name, start_ref, main_checkout, cfg)
            workspace_numbers.ensure(
                paths.state_dir(main_checkout),
                main_checkout,
                Path(workspace["path"]),
                task_id=None,
                port_base=cfg["workspace"].get("port_base"),
                warnings=warnings,
            )
        except BaseException:
            _discard_partial(name, checkout, main_checkout, cfg)
            raise
        try:
            root = Path(workspace["path"])
            # The hook runs before the copy, so it never sees half the changes.
            setup = _run_setup(checkout, main_checkout, cfg, workspace,
                               timeout_minutes or cfg["verify"]["timeout_minutes"])
            copied = _copy(pending, checkout, root, warnings)
            ready, checks = _run_checks(main_checkout, cfg, root, timeout_minutes)
        finally:
            warnings += _remove(name, workspace, checkout, main_checkout, cfg)

    passed = (setup["status"] != "failed" and (ready is None or ready["status"] == "passed")
              and all(check["status"] == "passed" for check in checks.values()))
    records.write(paths.state_dir(main_checkout), digest, setup["status"], ready["status"] if ready else None,
                  {name: check["status"] for name, check in checks.items()})
    return {"workspace": name, "branch": branch, "commit": commit, "setup": setup, "copied": copied,
            "ready": ready, "checks": checks, "passed": passed}, warnings


def _digest(checkout: Path, cfg: dict[str, Any]) -> str:
    """What a trial tries: each command and its folder, `ready` and the setup hook. `ci` and the time
    limits do not change what runs."""
    ready = cfg["verify"].get("ready")
    tried = {"checks": {name: [check["command"], check["cwd"]] for name, check in cfg["checks"].items()},
             "ready": [ready["command"], ready["cwd"]] if ready else None,
             "setup": workspaces.hook(checkout, cfg, "setup")}
    return "sha256:" + hashlib.sha256(json.dumps(tried, sort_keys=True).encode("utf-8")).hexdigest()


def record_warnings(checkout: Path, main_checkout: Path, cfg: dict[str, Any]) -> list[str]:
    """What `doctor` says while the checks of `checkout`'s config have not passed in a trial."""
    if not cfg["checks"]:  # a trial would refuse to run; `doctor` already asks for checks
        return []
    record = records.read(paths.state_dir(main_checkout))
    again = "run `swfactory init --trial`"
    if record is None:
        return [f"the checks were never tried in a throwaway workspace: {again}"]
    if record["digest"] != _digest(checkout, cfg):
        return [f"the checks, `[verify] ready` or the setup hook changed since the last trial: {again}"]
    failed = ["the setup hook"] if record.get("setup") == "failed" else []
    if record.get("ready") not in (None, "passed"):
        failed.append("`[verify] ready`")
    failed += [c["name"] for c in record["checks"] if c["status"] not in ("passed", "not_run")]
    if failed:
        return [f"the checks failed in the last trial ({', '.join(failed)}): fix it and {again}"]
    return []


def _base_warnings(main_checkout: Path, base: str, in_worktree: bool) -> list[str]:
    if in_worktree:
        return []
    warnings = []
    branch = git.current_branch(main_checkout)
    if branch != base:
        warnings.append(f"the main checkout is on {branch or 'a detached HEAD'}, not {base}: the trial starts "
                        "from the base branch and only its uncommitted changes are copied")
    return warnings


def _run_setup(checkout: Path, main_checkout: Path, cfg: dict[str, Any], workspace: dict[str, str],
               minutes: int) -> dict[str, Any]:
    """How the workspace's setup hook ended: `ran`, `failed` (with the end of its output) or `none`
    (the repo has no setup hook)."""
    command = workspaces.hook(checkout, cfg, "setup")
    if not command:
        return {"status": "none"}
    _announce("trial: running the setup hook")
    path = Path(workspace["path"])
    done = workspaces.run_hook(command, path, workspaces.hook_env(main_checkout, path, workspace["branch"], cfg),
                               minutes * SECONDS_PER_MINUTE)
    if done.exit_code == 0:
        return {"status": "ran"}
    late = ""
    if done.exit_code is None:
        late = f"\nthe setup hook did not finish in {minutes} minute{'s' if minutes != 1 else ''}"
    return {"status": "failed", "output": redact_secrets(done.output + late)[-OUTPUT_CHARS:]}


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


def _run_checks(main_checkout: Path, cfg: dict[str, Any], root: Path,
                timeout_minutes: int | None) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    """`[verify] ready`, then every check, `ci = true` ones included. When `ready` fails the checks
    are not run, as in `task verify`."""
    results: dict[str, dict[str, Any]] = {}
    ws_env = workspaces.workspace_env(main_checkout, root, cfg)
    with tempfile.TemporaryDirectory(prefix="swfactory-trial-", ignore_cleanup_errors=True) as folder:
        ready = None
        if command := cfg["verify"].get("ready"):
            ready = _execute("ready", command, root, Path(folder) / "ready.txt", READY_MINUTES, ws_env)
        for number, (name, check) in enumerate(cfg["checks"].items(), start=1):
            if ready and ready["status"] != "passed":
                entry = {"command": redact_secrets(check["command"]), "status": "not_run", "seconds": 0.0,
                         "busy_cores": None, "peak_memory_mb": None,
                         "output": "the environment is not ready (`[verify] ready` failed)"}
            else:
                minutes = timeout_minutes or check.get("timeout_minutes") or cfg["verify"]["timeout_minutes"]
                entry = _execute(name, check, root, Path(folder) / f"check-{number}.txt", minutes, ws_env)
            results[name] = {**entry, "ci": bool(check.get("ci"))}
    return ready, results


def _on_linux() -> bool:
    return sys.platform == "linux"


def _read_proc() -> tuple[int, int, int, int] | None:
    """Sample `(busy_jiffies, total_jiffies, mem_total_kb, mem_available_kb)` on Linux, or None."""
    if not _on_linux():
        return None
    try:
        stat = Path("/proc/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    cpu_line = next((line for line in stat.splitlines() if line.startswith("cpu ")), None)
    if cpu_line is None:
        return None
    try:
        fields = [int(part) for part in cpu_line.split()[1:]]
    except ValueError:
        return None
    if len(fields) < 4:
        return None
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
    total = sum(fields[:8])
    mem = facts.read_meminfo()
    if mem is None:
        return None
    return total - idle, total, mem[0], mem[1]


def _summarize_resources(start: tuple[int, int, int, int] | None,
                         samples: list[tuple[int, int, int, int]],
                         end: tuple[int, int, int, int] | None) -> tuple[float | None, float | None]:
    """Average busy cores (1 decimal) and peak memory delta in MB above the start."""
    if start is None or end is None:
        return None, None
    d_total = end[1] - start[1]
    d_busy = end[0] - start[0]
    cores = os.cpu_count() or 1
    busy_cores = round(max(0.0, (d_busy / d_total) * cores), 1) if d_total > 0 and d_busy >= 0 else None
    start_used_mb = (start[2] - start[3]) / 1024
    peak_used_mb = max((s[2] - s[3]) / 1024 for s in (start, *samples, end))
    peak_memory_mb = round(max(0.0, peak_used_mb - start_used_mb), 1)
    return busy_cores, peak_memory_mb


def _execute(name: str, check: config.Check, root: Path, log: Path, minutes: int,
             env: dict[str, str] | None = None) -> dict[str, Any]:
    _announce(f"trial: running {name} (output: {log})")
    started = time.monotonic()
    start_sample = _read_proc()
    samples: list[tuple[int, int, int, int]] = []
    stop = threading.Event()
    sampler: threading.Thread | None = None
    if start_sample is not None:
        def poll() -> None:
            while not stop.wait(SAMPLE_INTERVAL):
                if (sample := _read_proc()) is not None:
                    samples.append(sample)

        sampler = threading.Thread(target=poll, daemon=True)
        sampler.start()
    try:
        done = runner.run(check["command"], root, check["cwd"], log, minutes, env)
    finally:
        stop.set()
        if sampler is not None:
            sampler.join()
    end_sample = _read_proc() if start_sample is not None else None
    busy_cores, peak_memory_mb = _summarize_resources(start_sample, samples, end_sample)
    return {"command": redact_secrets(check["command"]), "status": "timed_out" if done.timed_out else done.status,
            "seconds": round(time.monotonic() - started, 1),
            "busy_cores": busy_cores, "peak_memory_mb": peak_memory_mb,
            "output": "" if done.status == "passed" else done.output[-OUTPUT_CHARS:]}


def _announce(line: str) -> None:
    print(redact_secrets(line), file=sys.stderr, flush=True)


def _remove(name: str, workspace: dict[str, str], checkout: Path, main_checkout: Path,
            cfg: dict[str, Any]) -> list[str]:
    """Remove the throwaway workspace and its branch; what could not be removed is a warning."""
    warnings = []
    path = Path(workspace["path"])
    try:
        if (command := workspaces.hook(checkout, cfg, "archive")) and workspaces.exists(path):
            env = workspaces.hook_env(main_checkout, path, workspace["branch"], cfg)
            if workspaces.run_hook(command, path, env, workspaces.ARCHIVE_TIMEOUT).exit_code != 0:
                warnings.append("the archive hook failed and was ignored: what it should have removed "
                                "may be left behind")
        workspaces.remove(path, main_checkout, force=True)
        workspace_numbers.release(paths.state_dir(main_checkout), name)
        if git.ref_exists(f"refs/heads/{workspace['branch']}", main_checkout):
            git.delete_branch(workspace["branch"], main_checkout)
    except FactoryError as exc:
        warnings.append(redact_secrets(f"the trial workspace {name} was not removed, remove it with "
                                     f"`git worktree remove --force {path}`: {exc.message}"))
    return warnings


def _discard_partial(name: str, checkout: Path, main_checkout: Path, cfg: dict[str, Any]) -> None:
    """After a creation that failed, remove the workspace if Git made it anyway."""
    path = workspaces.root(main_checkout, cfg).resolve() / name
    if path in git.worktree_paths(main_checkout):
        for warning in _remove(name, {"path": str(path), "branch": name}, checkout, main_checkout, cfg):
            _announce(f"trial: {warning}")
