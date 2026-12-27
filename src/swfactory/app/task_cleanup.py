"""Task workspace cleanup: preview, archive hook, removal, and auto-cleanup retries.

Raises FactoryError with these codes:
- workspace_not_clean (EXIT_PRECONDITION): `task cleanup` of a workspace with uncommitted files.
- workspace_in_use (EXIT_PRECONDITION): `task cleanup` of a workspace where an agent (lead, reviewer, subagent)
  is still running; `details` lists them.
- archive_hook_failed (EXIT_PRECONDITION): `task cleanup` refused because the repo's archive hook failed.
"""

from __future__ import annotations

import contextlib
from typing import Any

from swfactory.adapters import git, hosts
from swfactory.app import spawn, task_catalog, task_context, workspaces
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import task_states
from swfactory.store import runs, workspace_numbers
from swfactory.store.state import State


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


def try_auto_cleanup(task_id: str, ctx: Context) -> list[str]:
    """Close ended agents' terminals and clean up when `git.cleanup` is `always`. Never closes a
    terminal while any run of the task is still alive; never raises."""
    if alive := workspace_in_use(task_id, ctx):
        return [f"the workspace of {task_id} was kept: {_in_use_refusal(task_id, alive).message}"]
    task_runs = runs.list_runs(ctx.store.root, {"kind": "task", "id": task_id})
    seen_terminals: set[tuple[str, str]] = set()
    for run in task_runs:
        terminal = run.get("terminal")
        opener_name = str((terminal.get("opener") if terminal else None) or hosts.LEGACY_OPENER)
        ref = terminal.get("ref") if terminal else None
        if not ref or opener_name == "manual":
            continue
        key = (opener_name, str(ref))
        if key not in seen_terminals:
            seen_terminals.add(key)
            spawn.close(run)
    try:
        return cleanup(task_id, ctx)[1]
    except FactoryError as exc:
        return [f"the workspace of {task_id} was kept: {exc.message}"]


def _archive(task_id: str, record: State, ctx: Context, ignore_hook_failure: bool) -> str | None:
    """Run the archive hook in the workspace. A failure refuses the removal unless `ignore_hook_failure`;
    then it is returned as the text of what failed, else None."""
    command = workspaces.hook(ctx.main_checkout, task_context.task_config(ctx), "archive")
    if not command:
        return None
    path = task_context.workspace_path(record)
    ws = record["workspace"]
    assert ws is not None
    env = workspaces.hook_env(ctx.main_checkout, path, str(ws["branch"]), task_context.task_config(ctx), task_id)
    done = workspaces.run_hook(command, path, env, workspaces.ARCHIVE_TIMEOUT)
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
    """The agents of a task (lead, reviewer, subagents...) whose process is still alive: removing the
    workspace under them would break them. Read-only."""
    return [{"run": run["id"], "role": run["role"], "provider": run["provider"]}
            for run in runs.list_runs(ctx.store.root, {"kind": "task", "id": task_id})
            if runs.liveness(run) == "alive"]


def _in_use_refusal(task_id: str, alive: list[dict[str, Any]]) -> FactoryError:
    who = ", ".join(f"the {a['role']} ({a['provider']})" if a.get("provider") else f"the {a['role']}" for a in alive)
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
    alive = workspace_in_use(task_id, ctx)
    if alive:
        error = _in_use_refusal(task_id, alive)
        refusal = {"code": error.code, "message": error.message, "details": [f"{a['role']} {a['run']}" for a in alive]}
    elif leftovers:
        refusal = {"code": "workspace_not_clean", "message": f"the workspace of {task_id} has uncommitted files: "
                   "commit or discard them first", "details": leftovers[:20]}
    hook = bool(present and workspaces.hook(ctx.main_checkout, task_context.task_config(ctx), "archive"))
    steps = [f"Run the archive hook, then remove the workspace {path}." if hook else
             f"Remove the workspace {path}." if present else f"Forget the workspace {path} (the folder is gone)."]
    if branch:
        steps.append(f"Delete the local branch {branch} (the merge is on the base branch).")
    return {"task": task_id, "state": record["state"], "path": str(path), "workspace_present": present,
            "branch": branch, "archive_hook": hook,
            "uncommitted": leftovers[:20], "uncommitted_count": len(leftovers),
            "ignored": ignored[:5], "ignored_count": len(ignored), "refusal": refusal, "steps": steps}


def cleanup(task_id: str, ctx: Context, keep: bool = False,
            ignore_hook_failure: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Remove a merged task's workspace and its local branch (or, with `keep`, record that the
    person keeps them). Refused while an agent still runs in the workspace (`workspace_in_use`), while it
    has uncommitted or untracked files, and when the
    repo's archive hook fails (unless `ignore_hook_failure`)."""
    _, record = task_catalog.started_task(task_id, ctx)
    if record["state"] != "done":
        task_states.reject(record, "clean up", f"it is {record['state']}; only a merged (done) task is cleaned up")
    if keep:
        ctx.store.update_task(task_id, lambda s: {**s, "cleanup": "kept"}, "cleanup_kept")
        return {"task": task_id, "kept": True}, []
    workspace = record.get("workspace")
    path = task_context.workspace_path(record)
    if alive := workspace_in_use(task_id, ctx):
        raise _in_use_refusal(task_id, alive)
    if path.is_dir():
        leftovers = git.run(["status", "--porcelain"], path).splitlines()
        if leftovers:
            raise FactoryError("workspace_not_clean", f"the workspace of {task_id} has uncommitted files",
                               EXIT_PRECONDITION, leftovers[:20])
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
    return (record is not None and record["state"] == "done" and cfg["git"]["cleanup"] in ("ask", "always")
            and not record.get("cleanup") and bool(record.get("workspace"))
            and task_context.workspace_path(record).is_dir())


def retry_cleanups(ctx: Context) -> list[str]:
    """Retry cleanup for merged tasks when `git.cleanup` is `always` and the workspace is still
    present. Cheap when nothing is pending; never raises."""
    try:
        cfg = task_context.task_config(ctx)
    except FactoryError as exc:
        return [f"cannot retry cleanup: {exc.message}"]
    if cfg["git"]["cleanup"] != "always" or not ctx.store.root.is_dir():
        return []
    warnings: list[str] = []
    for path in sorted(ctx.store.root.glob("*.events.jsonl")):
        task_id = path.name.removesuffix(".events.jsonl")
        try:
            record = ctx.store.read_task(task_id)
            if not cleanup_pending(record, cfg):
                continue
            found = try_auto_cleanup(task_id, ctx)
            if found:
                record_merge_warnings(task_id, found, ctx)
                warnings += found
        except FactoryError as exc:
            msg = f"the workspace of {task_id} was kept: {exc.message}"
            with contextlib.suppress(FactoryError):
                record_merge_warnings(task_id, [msg], ctx)
            warnings.append(msg)
    return warnings
