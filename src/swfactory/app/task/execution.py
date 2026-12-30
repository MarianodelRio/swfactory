"""Running checks and verify environments: readiness, environment variables, evidence folders.

Raises FactoryError with these codes:
- environment_not_ready (EXIT_PRECONDITION): `[verify] ready` did not exit 0.
- checks_missing (EXIT_PRECONDITION): `swfactory check` without any check configured.
"""

from __future__ import annotations

import contextlib
import datetime
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from swfactory.adapters import git, runner
from swfactory.app import task_context, workspaces
from swfactory.app.task_context import Context
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError, redact_secrets
from swfactory.store import config, locks, workspace_numbers

READY_TIMEOUT_SECONDS = 120  # `[verify] ready` only asks whether the environment is up
UNCOMMITTED_VERIFY = "the workspace has uncommitted changes: commit them and verify again before finishing"


def timeout_minutes(entry: Mapping[str, Any], cfg: dict[str, Any]) -> int:
    """A project check may set its own limit; AC commands use `verify.timeout_minutes`."""
    own = [cfg["checks"][name].get("timeout_minutes") for name in entry["checks"]]
    return int(next((minutes for minutes in own if minutes), cfg["verify"]["timeout_minutes"]))


@contextlib.contextmanager
def changed_env(base: str | None, cwd: Path) -> Iterator[dict[str, str]]:
    """`SWFACTORY_BASE` (the merge-base commit) and `SWFACTORY_CHANGED` (path of a temp file with one
    changed path per line, committed since base plus uncommitted working-tree changes)."""
    if not base:
        yield {}
        return
    try:
        merge_base = git.merge_base(base, cwd)
        committed = git.changed_files(base, cwd)
        changed, untracked = git.uncommitted(cwd)
    except FactoryError:
        yield {}
        return
    paths = sorted(set(committed) | set(changed) | set(untracked))
    with tempfile.TemporaryDirectory(prefix="swfactory-changed-") as folder:
        file = Path(folder) / "changed.txt"
        file.write_text("".join(f"{path}\n" for path in paths), encoding="utf-8")
        yield {"SWFACTORY_BASE": merge_base, "SWFACTORY_CHANGED": str(file)}


def jobs_env(cfg: dict[str, Any]) -> dict[str, str]:
    """What tells a check how many processes to use when verifies are limited: the cores divided
    by the slots, also as pytest-xdist's `-n auto` unless the person set that."""
    slots = config.verify_slots(cfg)
    if slots is None:
        return {}
    jobs = str(max(1, (os.cpu_count() or 1) // slots))
    env = {"SWFACTORY_JOBS": jobs}
    if "PYTEST_XDIST_AUTO_NUM_WORKERS" not in os.environ:
        env["PYTEST_XDIST_AUTO_NUM_WORKERS"] = jobs
    return env


def workspace_env(cwd: Path, ctx: Context, cfg: dict[str, Any], task_id: str | None = None) -> dict[str, str | None]:
    """Workspace number/id/port env for `cwd`, or None-values to clear inherited vars in the main checkout."""
    ws_env = workspaces.workspace_env(ctx.main_checkout, cwd, cfg, task_id=task_id)
    if ws_env:
        return dict(ws_env)
    return {name: None for name in workspace_numbers.ENV_VARS}


def announce(line: str) -> None:
    """Tell whoever is waiting where to follow the output; stdout is left to the result."""
    print(redact_secrets(line), file=sys.stderr, flush=True)


def untracked_warning(untracked: list[str]) -> list[str]:
    """Untracked files are not part of the branch: a new module left out would break it."""
    if not untracked:
        return []
    listed = ", ".join(untracked[:5]) + (", ..." if len(untracked) > 5 else "")
    return [f"untracked files are not part of the branch ({listed}): commit them if they belong to the work"]


def evidence_dir(task_id: str, ctx: Context) -> Path:
    """A new folder for one run's evidence, `evidence/<task>/<UTC time>`, so a later run never
    overwrites the output an earlier event points to."""
    base = ctx.store.root / "evidence" / task_id
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    folder, number = base / stamp, 1
    while True:
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            number += 1
            folder = base / f"{stamp}-{number}"


def require_ready(cfg: dict[str, Any], root: Path, details: Callable[[str], list[str]],
                  env: Mapping[str, str | None] | None = None) -> None:
    """Run `[verify] ready` in `root`; unless it exits 0, fail with `environment_not_ready`, with
    what `details` makes of its output."""
    ready = cfg["verify"].get("ready")
    if not ready:
        return
    command, subdir = ready["command"], ready["cwd"]
    reason = system.shell_only(command)  # why it cannot run, as text
    if reason is None and subdir and not (root / subdir).is_dir():
        reason = f"cwd `{subdir}` is not a folder in {root}"
    if reason is None:
        returncode, outcome = runner.run_ready(command, root / subdir, READY_TIMEOUT_SECONDS, env=env)
        if returncode == 0:
            return
        if returncode is None:
            reason = outcome
    if reason is not None:
        outcome = f"not run: {reason}"
    message = f"the environment is not ready (`{command}` failed): start it, then verify again"
    raise FactoryError("environment_not_ready", redact_secrets(message), EXIT_PRECONDITION,
                       details(f"command: {command}\n{outcome}\n"),
                       next="tell the person, with this output; never start shared services from the task's worktree")


def run_checks(cwd: Path, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """`swfactory check`: run the project checks in `cwd`, for a quick change outside any task.
    `ci = true` checks are skipped unless `[verify] ci_checks = "local"`. Nothing is recorded: the
    output can be followed in a temporary file, kept only for a check that did not pass, whose
    output (its end) is also returned."""
    cfg = task_context.task_config(ctx)
    checks = cfg["checks"]
    if not checks:
        raise FactoryError("checks_missing", "no checks are configured in .factory/config.toml", EXIT_PRECONDITION,
                           next="add them under [checks] in .factory/config.toml (/factory-init proposes them)")
    # Nothing is recorded here, so the end of the output goes in the error itself.
    results: dict[str, dict[str, Any]] = {}
    ws_env = workspace_env(cwd, ctx, cfg)
    env: dict[str, str | None] = {**jobs_env(cfg), **ws_env}
    defer = cfg["verify"]["ci_checks"] == "defer"
    skipped = [name for name, check in checks.items() if defer and check.get("ci")]
    to_run = [(number, name, check) for number, (name, check) in enumerate(checks.items(), start=1)
              if name not in skipped]
    light = [(n, name, check) for n, name, check in to_run if check.get("slot") is False]
    heavy = [(n, name, check) for n, name, check in to_run if check.get("slot") is not False]
    slots = config.verify_slots(cfg)
    if to_run:
        require_ready(cfg, cwd, lambda report: [redact_secrets(report)[-workspaces.OUTPUT_CHARS:]], env=ws_env)
    folder = Path(tempfile.mkdtemp(prefix="swfactory-check-"))
    keep = False
    try:
        with changed_env(ctx.base(), cwd) as c_env:
            full_env = {**env, **c_env}

            def run_group(group: list[tuple[int, str, Any]]) -> None:
                nonlocal keep
                for number, name, check in group:
                    log = folder / f"check-{number}.txt"
                    announce(f"check: running {name} (output: {log})")
                    started = time.monotonic()
                    done = runner.run(check["command"], cwd, check["cwd"], log,
                                      timeout_minutes({"checks": [name]}, cfg), full_env)
                    kept = {"passed": "", "failed": done.output[-workspaces.OUTPUT_CHARS:],
                            "not_run": done.output}[done.status]
                    results[name] = {"command": check["command"], "status": done.status, "output": kept,
                                     "seconds": round(time.monotonic() - started, 1)}
                    if done.status != "passed":
                        results[name]["log"], keep = str(log), True

            run_group(light)
            if any(r["status"] != "passed" for r in results.values()):
                for number, name, check in heavy:
                    log = folder / f"check-{number}.txt"
                    note = "not run: skipped because a light check failed"
                    log.write_text(redact_secrets(f"command: {check['command']}\n{note}\n"), encoding="utf-8")
                    results[name] = {"command": check["command"], "status": "not_run", "output": note,
                                     "seconds": 0.0, "log": str(log)}
                    keep = True
            elif heavy:
                lock = (locks.shared_verify(ctx.store.root, "swfactory check", slots=slots)
                        if slots else contextlib.nullcontext())
                with lock:
                    run_group(heavy)
    finally:
        if not keep:
            shutil.rmtree(folder, ignore_errors=True)
    warnings = [f"left to the PR's CI, not run: {', '.join(skipped)}"] if skipped else []
    data = {"passed": all(r["status"] == "passed" for r in results.values()), "checks": results, "skipped": skipped}
    return data, warnings
