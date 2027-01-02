"""Read-only task views and state/liveness projections."""

from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import Any

from swfactory.app import task_context, workspaces
from swfactory.app.task import cards as task_cards
from swfactory.app.task_context import Context
from swfactory.core.output import redact_secrets
from swfactory.domain import task_states
from swfactory.store import runs
from swfactory.store.state import State, parse

ACTIVE = ("in_progress", "in_review", "blocked", "interrupted")
_MISSING: Any = object()


def base_name(ctx: Context, ask: bool) -> str:
    """The base branch for a message; without `ask`, only if Orca was already asked."""
    return (ctx.base() if ask else ctx.known_base()) or "the base branch"


def view(task: dict[str, Any], ctx: Context, ask: bool = True, record: Any = _MISSING,
         records: Mapping[str, State | None] | None = None) -> dict[str, Any]:
    """The task with its state and the reason it is not ready. Without `ask`, Orca is not asked
    for the base branch's name."""
    actual: State | None = ctx.store.read_task(task["id"]) if record is _MISSING else record
    state, reason = ((actual["state"], actual.get("blocked_reason"))
                     if actual is not None else _computed(task, ctx, ask, records=records))
    workspace = actual.get("workspace") if actual is not None else None
    return {
        "id": task["id"],
        "title": redact_secrets(str(task["title"])) if task.get("title") is not None else None,
        "change": task["change"],
        "state": state,
        "reason": reason,
        "depends_on": task.get("depends_on", []),
        "workspace": str(workspaces.path_of(workspace)) if workspace else None,
        "branch": workspace.get("branch") if workspace else None,
    }


def task_state(task: Mapping[str, Any], record: State | None, records: Mapping[str, State | None]) -> str:
    """Effective state of a task from its state record or dependencies."""
    if record is not None:
        return str(record["state"])
    if not task.get("approved"):
        return "pending"
    for dep_id in task.get("depends_on") or ():
        dep_rec = records.get(dep_id)
        if dep_rec is None or dep_rec["state"] != "done":
            return "pending"
    return "ready"


def _computed(task: dict[str, Any], ctx: Context, ask: bool = True,
              records: Mapping[str, State | None] | None = None) -> tuple[str, str | None]:
    """`pending` or `ready` for a task without a state file: approval valid and every dependency
    `done` (merged into the base branch)."""
    if not task["approved"]:
        return "pending", f"{task['change']} is awaiting approval"
    for dep in task.get("depends_on", []):
        record = records.get(dep) if records is not None else ctx.store.read_task(dep)
        if record is not None and record["state"] == "to_merge":
            return "pending", f"waiting for {dep} to be merged into {base_name(ctx, ask)}"
        if record is None or record["state"] != "done":
            return "pending", f"waiting for {dep} to be done"
    return "ready", None


def unverified(task: dict[str, Any], record: State) -> list[str]:
    acceptance = record.get("acceptance") or {}
    return [ac for ac in task["acceptance"]
            if (entry.get("status") if (entry := acceptance.get(ac)) else None) != "verified"]


def unpublished(record: State | None) -> bool:
    """Whether a finished task has not opened its PR yet."""
    return record is not None and record["state"] == "to_merge" and not record.get("pull_request")


def liveness_and_interrupt(task: dict[str, Any], ctx: Context,
                           persist: bool = True) -> tuple[str | None, State | None]:
    """Ask Orca about the lead agent of an `in_progress` or `in_review` task; a session that
    finished before `finish` moves the task to `interrupted` now (not with `persist` false: a
    preview changes nothing)."""
    record = ctx.store.read_task(task["id"])
    if record is None or record["state"] not in task_states.WORKING:
        return None, record
    attempt = record["attempts"][-1]["id"]
    liveness = runs.liveness_of(ctx.store.root, record["attempts"][-1].get("run"))
    if liveness == "finished" and persist:
        def interrupt(state: State) -> State:
            if state["state"] not in task_states.WORKING or state["attempts"][-1]["id"] != attempt:
                return state  # something else changed the task meanwhile
            return task_states.transition(state, "interrupt")

        record = ctx.store.update_task(task["id"], interrupt, "interrupted")
        task_cards.card(task, record, ctx)
    return liveness, record


def broken_link(record: State | None) -> bool | None:
    """True if the task's workspace folder no longer exists."""
    if record is None or record["state"] not in ACTIVE or not record.get("workspace"):
        return False
    return not workspaces.exists(task_context.workspace_path(record))


def minutes_since(timestamp: str | None) -> int | None:
    if not timestamp:
        return None
    return int((datetime.datetime.now(datetime.UTC) - parse(timestamp)).total_seconds() // 60)
