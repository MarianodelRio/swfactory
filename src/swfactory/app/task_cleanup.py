"""Task workspace cleanup: preview, archive hook, removal, and auto-cleanup retries.

Raises FactoryError with these codes:
- workspace_not_clean (EXIT_PRECONDITION): `task cleanup` of a workspace with uncommitted files.
- workspace_in_use (EXIT_PRECONDITION): `task cleanup` of a workspace where an agent (lead, reviewer, subagent)
  is still running; `details` lists them.
- archive_hook_failed (EXIT_PRECONDITION): `task cleanup` refused because the repo's archive hook failed.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from swfactory.adapters import git, hosts
from swfactory.app import run_control, spawn, task_catalog, task_context, workspaces
from swfactory.app.task_context import Context
from swfactory.core import clock, system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import task_states
from swfactory.store import runs, workspace_numbers
from swfactory.store.state import State

AUTO_RETIRE_QUIET_SECONDS = 10 * 60


def _own_run_id() -> str:
    return os.environ.get(runs.RUN_VARIABLE, "").strip()


def _terminal_key(run: runs.Run) -> tuple[str, str] | None:
    terminal = run.get("terminal")
    opener_name = str((terminal.get("opener") if terminal else None) or hosts.LEGACY_OPENER)
    ref = terminal.get("ref") if terminal else None
    if not ref or opener_name == "manual":
        return None
    return (opener_name, str(ref))


def _close_terminals(task_runs: Sequence[runs.Run], seen: set[tuple[str, str]] | None = None) -> None:
    seen_terminals = set() if seen is None else seen
    for run in task_runs:
        key = _terminal_key(run)
        if key and key not in seen_terminals:
            seen_terminals.add(key)
            spawn.close(run)


def retire_idle_agents(root: Path, task_id: str) -> list[runs.Run]:
    """Stop every idle agent of `task_id` and close its terminal, one at a time under a lock.
    Never stops the caller's own run (`SWFACTORY_RUN`). Returns the runs that were stopped."""
    own_run = _own_run_id()
    retired: list[runs.Run] = []
    seen: set[tuple[str, str]] = set()
    with system.exclusive_lock(root / ".retire.mutex"):
        for run in runs.list_runs(root, {"kind": "task", "id": task_id}):
            if run["id"] == own_run or not runs.is_idle(run):
                continue
            if run_control.stop(root, run["id"]):
                _close_terminals([run], seen)
                retired.append(run)
    return retired


def _idle_agents(task_runs: Sequence[runs.Run]) -> list[runs.Run]:
    own_run = _own_run_id()
    return [run for run in task_runs if run["id"] != own_run and runs.is_idle(run)]


def _busy_agents(task_runs: Sequence[runs.Run]) -> list[dict[str, Any]]:
    own_run = _own_run_id()
    return [{"run": run["id"], "role": run["role"], "provider": run["provider"]}
            for run in task_runs
            if runs.liveness(run) == "alive" and (run["id"] == own_run or not runs.is_idle(run))]


def _quiet_enough(record: State, idle: Sequence[runs.Run]) -> bool:
    merged_at = clock.parse_time(record.get("merged_at"))
    if merged_at is None:
        return False
    latest = merged_at
    for run in idle:
        event_at = clock.parse_time(run.get("last_event_at") or run.get("started_at") or run.get("created_at"))
        if event_at is None:
            return False
        if event_at > latest:
            latest = event_at
    now_dt = clock.parse_time(clock.now())
    return now_dt is not None and (now_dt - latest).total_seconds() >= AUTO_RETIRE_QUIET_SECONDS


def record_merge_warnings(task_id: str, warnings: list[str], ctx: Context) -> None:
    """Keep merge warnings on the task record via the state store, without duplicating existing ones."""
    if not warnings:
        return
    record = ctx.store.read_task(task_id)
    if record is None:
        return
    existing = list(record.get("merge_warnings") or [])
    if not any(w not in existing for w in warnings):
        return

    def apply(state: State) -> State:
        merged = list(dict.fromkeys([*(state.get("merge_warnings") or []), *warnings]))
        return {**state, "merge_warnings": merged}

    ctx.store.update_task(task_id, apply, "merge_warnings")


def _try_auto_cleanup(task_id: str, ctx: Context) -> list[str]:
    record = ctx.store.read_task(task_id)
    if record is None:
        return []
    path = task_context.workspace_path(record)
    if path.is_dir() and git.run(["status", "--porcelain"], path).splitlines():
        return [f"the workspace of {task_id} was kept: the workspace of {task_id} has uncommitted files"]
    task_runs = runs.list_runs(ctx.store.root, {"kind": "task", "id": task_id})
    if busy := _busy_agents(task_runs):
        return [f"the workspace of {task_id} was kept: {_in_use_refusal(task_id, busy).message}"]
    idle = _idle_agents(task_runs)
    retired: list[runs.Run] = []
    if idle:
        if not _quiet_enough(record, idle):
            return []
        retired = retire_idle_agents(ctx.store.root, task_id)
    seen = {k for r in retired if (k := _terminal_key(r))}
    _close_terminals([r for r in task_runs if runs.liveness(r) != "alive"], seen)
    try:
        return cleanup(task_id, ctx)[1]
    except FactoryError as exc:
        return [f"the workspace of {task_id} was kept: {exc.message}"]


def try_auto_cleanup(task_id: str, ctx: Context) -> list[str]:
    """Retire idle agents once quiet for 10 minutes, close terminals and clean up when `git.cleanup`
    is on. Never stops a busy agent or cleans a dirty workspace; never raises."""
    with system.exclusive_lock(ctx.store.root / ".cleanup.mutex"):
        return _try_auto_cleanup(task_id, ctx)


def _archive(task_id: str, record: State, ctx: Context, ignore_hook_failure: bool) -> str | None:
    """Run the archive hook in the workspace. A failure refuses the removal unless `ignore_hook_failure`;
    then it is returned as the text of what failed, else None."""
    path = task_context.workspace_path(record)
    ws = record["workspace"]
    assert ws is not None
    done = workspaces.run_archive(ctx.main_checkout, path, str(ws["branch"]), task_context.task_config(ctx), task_id)
    if done is None:
        return None
    if done.exit_code == 0:
        return None
    why = (f"did not end in {workspaces.ARCHIVE_TIMEOUT} seconds" if done.exit_code is None
           else f"failed (exit {done.exit_code})")
    if not ignore_hook_failure:
        message = (f"the archive hook {why}, so the workspace of {task_id} was kept. Fix the cause and run "
                   f"`swfactory task cleanup {task_id}` again, or add --ignore-hook-failure to remove it anyway. "
                   f"{done.output.strip()}")
        raise FactoryError("archive_hook_failed", message, EXIT_PRECONDITION)
    return done.output.strip() or why


def workspace_in_use(task_id: str, ctx: Context) -> list[dict[str, Any]]:
    """The busy agents of a task (lead, reviewer, subagents...) whose process is still alive: removing
    the workspace under them would break them. Idle agents are not listed (they are retired). Read-only."""
    return _busy_agents(runs.list_runs(ctx.store.root, {"kind": "task", "id": task_id}))


def _format_agents(agents: Sequence[Mapping[str, Any]]) -> str:
    return ", ".join(f"the {a['role']} ({a['provider']})" if a.get("provider") else f"the {a['role']}"
                     for a in agents)


def _in_use_refusal(task_id: str, alive: Sequence[Mapping[str, Any]]) -> FactoryError:
    who = _format_agents(alive)
    return FactoryError("workspace_in_use", f"{who} of {task_id} still {'runs' if len(alive) == 1 else 'run'} in its "
                        "workspace: close or stop it first", EXIT_PRECONDITION,
                        [f"{a['role']} {a['run']}" for a in alive])


def cleanup_preview(task_id: str, ctx: Context) -> dict[str, Any]:
    """What `cleanup` would remove, for the board to show before the person agrees, and `refusal` when it
    would be refused now. Changes nothing and does not run the archive hook."""
    _, record = task_catalog.started_task(task_id, ctx)
    if record["state"] != "done":
        task_states.reject(record, "clean up", f"it is {record['state']}; only a merged (done) task is cleaned up")
    path = task_context.workspace_path(record)
    ws = record.get("workspace")
    branch = ws.get("branch") if ws else None
    present = path.is_dir()
    leftovers = git.run(["status", "--porcelain"], path).splitlines() if present else []
    ignored = git.ignored_paths(path) if present else []
    refusal: dict[str, Any] | None = None
    task_runs = runs.list_runs(ctx.store.root, {"kind": "task", "id": task_id})
    busy = _busy_agents(task_runs)
    idle = _idle_agents(task_runs)
    if busy:
        error = _in_use_refusal(task_id, busy)
        refusal = {"code": error.code, "message": error.message, "details": [f"{a['role']} {a['run']}" for a in busy]}
    elif leftovers:
        refusal = {"code": "workspace_not_clean", "message": f"the workspace of {task_id} has uncommitted files: "
                   "commit or discard them first", "details": leftovers[:20]}
    hook = bool(present and workspaces.hook(ctx.main_checkout, task_context.task_config(ctx), "archive"))
    steps: list[str] = []
    if idle:
        noun = "terminal" if len(idle) == 1 else "terminals"
        steps.append(f"Stop {_format_agents(idle)} (idle) and close {'its' if len(idle) == 1 else 'their'} {noun}.")
    steps.append(f"Run the archive hook, then remove the workspace {path}." if hook else
                 f"Remove the workspace {path}." if present else f"Forget the workspace {path} (the folder is gone).")
    if branch:
        steps.append(f"Delete the local branch {branch} (the merge is on the base branch).")
    return {"task": task_id, "state": record["state"], "path": str(path), "workspace_present": present,
            "branch": branch, "archive_hook": hook,
            "uncommitted": leftovers[:20], "uncommitted_count": len(leftovers),
            "ignored": ignored[:5], "ignored_count": len(ignored), "refusal": refusal, "steps": steps}


def cleanup(task_id: str, ctx: Context, keep: bool = False,
            ignore_hook_failure: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Remove a merged task's workspace and its local branch (or, with `keep`, record that the
    person keeps them). Retires idle agents as a step; refused while a busy agent still runs in the
    workspace (`workspace_in_use`), while it has uncommitted or untracked files, and when the repo's
    archive hook fails (unless `ignore_hook_failure`)."""
    _, record = task_catalog.started_task(task_id, ctx)
    if record["state"] != "done":
        task_states.reject(record, "clean up", f"it is {record['state']}; only a merged (done) task is cleaned up")
    if keep:
        ctx.store.update_task(task_id, lambda s: {**s, "cleanup": "kept"}, "cleanup_kept")
        return {"task": task_id, "kept": True}, []
    workspace = record.get("workspace")
    path = task_context.workspace_path(record)
    if busy := workspace_in_use(task_id, ctx):
        raise _in_use_refusal(task_id, busy)
    if path.is_dir():
        leftovers = git.run(["status", "--porcelain"], path).splitlines()
        if leftovers:
            raise FactoryError("workspace_not_clean", f"the workspace of {task_id} has uncommitted files",
                               EXIT_PRECONDITION, leftovers[:20])
    retire_idle_agents(ctx.store.root, task_id)
    if alive := workspace_in_use(task_id, ctx):
        raise _in_use_refusal(task_id, alive)
    if path.is_dir():
        waived = _archive(task_id, record, ctx, ignore_hook_failure)
        workspaces.remove(path, ctx.main_checkout)
    else:
        waived = None
        workspaces.remove(path, ctx.main_checkout)  # forgets a folder that was deleted by hand
    workspace_numbers.release(ctx.store.root, path.name)
    warnings: list[str] = []
    if waived:
        warnings.append(f"the archive hook of {task_id} failed and was ignored: what it should have removed "
                        f"may be left behind ({waived})")
    branch = workspace.get("branch") if workspace else None
    if branch and git.ref_exists(f"refs/heads/{branch}", ctx.main_checkout):
        try:
            git.run(["branch", "-q", "-D", branch], ctx.main_checkout)
        except FactoryError as exc:
            warnings.append(f"the local branch {branch} was kept: {exc.message}")

    def finish_cleanup(state: State) -> State:
        kept_prefix = f"the workspace of {task_id} was kept:"
        remaining = [w for w in (state.get("merge_warnings") or []) if not w.startswith(kept_prefix)]
        state["cleanup"] = "done"
        if remaining:
            state["merge_warnings"] = remaining
        else:
            state.pop("merge_warnings", None)
        return state

    ctx.store.update_task(task_id, finish_cleanup, "cleanup")
    data = {"task": task_id, "workspace_removed": not path.is_dir(), "branch": branch}
    if waived:
        data["archive_hook_failed"] = True
    return data, warnings


def cleanup_pending(record: State | None, cfg: dict[str, Any]) -> bool:
    """A merged task whose workspace is still there and cleanup has not finished or been declined."""
    return (record is not None and record["state"] == "done" and bool(cfg["git"]["cleanup"])
            and not record.get("cleanup") and bool(record.get("workspace"))
            and task_context.workspace_path(record).is_dir())


def retry_cleanups(ctx: Context) -> list[str]:
    """Retry cleanup for merged tasks when `git.cleanup` is on and the workspace is still
    present. Cheap when nothing is pending; never raises."""
    try:
        cfg = task_context.task_config(ctx)
    except FactoryError as exc:
        return [f"cannot retry cleanup: {exc.message}"]
    if not cfg["git"]["cleanup"] or not ctx.store.root.is_dir():
        return []
    warnings: list[str] = []
    with system.exclusive_lock(ctx.store.root / ".cleanup.mutex"):
        for path in sorted(ctx.store.root.glob("*.events.jsonl")):
            task_id = path.name.removesuffix(".events.jsonl")
            try:
                record = ctx.store.read_task(task_id)
                if not cleanup_pending(record, cfg):
                    continue
                found = _try_auto_cleanup(task_id, ctx)
                if found:
                    record_merge_warnings(task_id, found, ctx)
                    warnings += found
            except FactoryError as exc:
                msg = f"the workspace of {task_id} was kept: {exc.message}"
                with contextlib.suppress(FactoryError):
                    record_merge_warnings(task_id, [msg], ctx)
                warnings.append(msg)
    return warnings
