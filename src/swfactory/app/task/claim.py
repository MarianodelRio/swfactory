"""Task claiming and workspace creation.

Raises FactoryError with these codes:
- task_not_found (EXIT_PRECONDITION): no approved change has a task with that id.
- task_claimed (EXIT_CONFLICT): the task is already claimed (from swfactory.store.state).
- task_not_ready (EXIT_PRECONDITION): claim of a task that is not `ready` (the reason is given).
- approval_not_on_base (EXIT_PRECONDITION): the approval commit is not on the base branch.
Plus the codes of workspace hosts via `adapters/hosts.py` (for example `adapters/orca.py`:
Orca unavailable, not local, ...).
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

from swfactory.adapters import git, hosts
from swfactory.app import task_context, workspaces
from swfactory.app.design import design, planning
from swfactory.app.task import branch as task_branch
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import views as task_views
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_CONFLICT, EXIT_PRECONDITION, FactoryError
from swfactory.domain import task_states
from swfactory.store import designs, workspace_numbers
from swfactory.store.state import State


def _off_todo(task_id: str, ctx: Context) -> list[str]:
    """Take a started task off the to-do list. The claim is already made: a failure only warns."""
    try:
        planning.prune_todo(ctx.store.root, lambda planned: planned != task_id)
    except (FactoryError, OSError) as exc:
        return [f"{task_id} was not taken off the to-do list: {exc}"]
    return []


def claim(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Claim a ready task and create its workspace (a Git worktree, shown by Orca) from the latest base
    branch (fetched first, so the work starts from what is on the remote)."""
    task = task_catalog.find_task(task_id, ctx)
    with ctx.store.claim_lock(task_id):
        if ctx.store.has_claim(task_id) and ctx.store.read_task(task_id) is None:
            ctx.store.release_claim(task_id)
        if ctx.store.read_claim(task_id) is not None:
            raise FactoryError("task_claimed", f"{task_id} is already claimed", EXIT_CONFLICT,
                               next=f"swfactory task show {task_id}")
        base = ctx.base_or_raise()
        synced = task_branch.sync_repo(ctx)
        shown = task_views.view(task, ctx)
        if shown["state"] != "ready":
            raise FactoryError("task_not_ready", f"{task_id} is {shown['state']}: {shown['reason']}", EXIT_PRECONDITION,
                               next=f"swfactory task show {task_id}")
        start_ref = _approved_start(task["change"], base, ctx)

        ctx.store.create_claim(task_id, 1)
        port_warnings: list[str] = []
        try:
            name = f"{task_id.lower()}-{design.slugify(task['title'])}"  # the workspace and its branch
            cfg = task_context.task_config(ctx)
            workspace = workspaces.create(name, start_ref, ctx.main_checkout, cfg)
            workspace_numbers.ensure(
                ctx.store.root,
                ctx.main_checkout,
                Path(workspace["path"]),
                task_id=task_id,
                port_base=cfg["workspace"].get("port_base"),
                warnings=port_warnings,
            )
            try:
                def start(state: State) -> State:
                    state = task_states.transition(state, "claim", current="ready")
                    state["workspace"] = {"path": workspace["path"], "branch": workspace["branch"]}
                    state["attempts"] = [task_context.new_attempt(1)]
                    return state

                ctx.store.update_task(task_id, start, "claim")
            except BaseException:  # the worktree was made for nothing
                _discard_workspace(workspace, ctx)
                raise
        except BaseException:  # also Ctrl-C and SIGTERM: no claim without a task
            ctx.store.release_claim(task_id)  # the task goes back to ready
            raise
    synced += _off_todo(task_id, ctx) + task_branch.push_quietly(workspace["branch"], ctx)
    next_action = f"launch the lead agent (swfactory task launch {task_id})"
    warnings = port_warnings + synced + hosts.register_repo(ctx.main_checkout, task_context.min_version(ctx))
    warnings += hosts.update_card(Path(workspace["path"]), task_id, task["title"], "in_progress", next_action,
                                  discover=True)
    data = {"task": task_id, "state": "in_progress", "workspace": workspace["path"], "path": workspace["path"],
            "branch": workspace["branch"], "base": start_ref, "attempt": 1}
    return data, warnings


def _discard_workspace(workspace: dict[str, str], ctx: Context) -> None:
    """Remove a workspace that was just created and is not wanted (best effort)."""
    ws_path = Path(workspace["path"])
    with contextlib.suppress(FactoryError):
        workspaces.remove(ws_path, ctx.main_checkout, force=True)
    with contextlib.suppress(FactoryError):
        workspace_numbers.release(ctx.store.root, ws_path.name)
    with contextlib.suppress(FactoryError):
        if git.ref_exists(f"refs/heads/{workspace['branch']}", ctx.main_checkout):
            git.delete_branch(workspace["branch"], ctx.main_checkout)


def _approved_start(change_id: str, base: str, ctx: Context) -> str:
    """The ref a task workspace starts from: `origin/<base>` when the approval is already there,
    else the local base branch (an approval that could not be pushed yet)."""
    folder = designs.change_folder(ctx.changes_dir, change_id)
    approval = (designs.approval_of(folder) if folder else None) or {}
    for ref in (f"origin/{base}", base):
        on_ref = git.show_file(ref, f".factory/changes/{folder.name if folder else change_id}/approval.json",
                               ctx.main_checkout)
        if on_ref is not None and json.loads(on_ref).get("design_digest") == approval.get("design_digest"):
            return ref
    message = f"the approval of {change_id} is not committed on {base}"
    raise FactoryError("approval_not_on_base", message, EXIT_PRECONDITION)
