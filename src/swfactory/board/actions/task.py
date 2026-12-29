"""Board actions for tasks."""

from __future__ import annotations

from swfactory.app.design import planning
from swfactory.app.pilot import pilot as app_pilot
from swfactory.app.review import reviewers
from swfactory.app.task import approvals as task_approvals
from swfactory.app.task import claim as task_claim
from swfactory.app.task import launch as task_launch
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import (
    AGENT,
    REVIEWER,
    TASK_ID,
    Action,
    Params,
    Result,
    agent,
    flag,
    task_id,
    text,
    unless_unconfirmed,
)
from swfactory.core.output import FactoryError


def _todo(p: Params, ctx: Context) -> Result:
    remove = p["remove"]
    return planning.set_todo(p["task"], remove, ctx)


def _launch(p: Params, ctx: Context) -> Result:
    task = p["task"]
    lead_agent, reviewer = p["agent"], p["reviewer"]
    reviewers.launch_choices(lead_agent, reviewer, ctx)  # a bad choice claims nothing
    _, warnings = task_claim.claim(task, ctx)
    try:
        data, more = task_launch.launch(task, lead_agent, reviewer, ctx)
    except FactoryError as exc:
        unless_unconfirmed(
            exc,
            f"{task} was claimed but its lead agent did not start: {exc.message}. "
            f"Launch it with /factory-build {task} or recover it with /factory-status",
        )
        raise
    return data, warnings + more


def _approve_category(p: Params, ctx: Context) -> Result:
    return task_approvals.approve_category(p["task"], p["category"], p["note"], ctx)


def _merge(p: Params, ctx: Context) -> Result:
    return app_pilot.request_merge(ctx, p["task"], changed_by="board")


TODO_TASK = Action(
    route="/api/tasks/todo",
    fields=(flag("remove"), task_id("task")),
    handler=_todo,
    examples=({"task": TASK_ID}, {"task": TASK_ID, "remove": True}),
)

LAUNCH_TASK = Action(
    route="/api/tasks/launch",
    tracks_start=True,
    fields=(task_id("task"), agent("agent"), agent("reviewer")),
    handler=_launch,
    examples=({"task": TASK_ID, "agent": AGENT, "reviewer": REVIEWER},),
)

APPROVE_CATEGORY = Action(
    route="/api/tasks/approve-category",
    fields=(task_id("task"), text("category"), text("note")),
    handler=_approve_category,
    examples=({"task": TASK_ID, "category": "bookings", "note": "ok"},),
)

MERGE_TASK = Action(
    route="/api/tasks/merge",
    fields=(task_id("task"),),
    handler=_merge,
    locked=False,  # only asks: the engine merges it
    examples=({"task": TASK_ID},),
)
