"""Board actions for tasks."""

from __future__ import annotations

from swfactory.app import (
    pilot as app_pilot,
)
from swfactory.app import (
    planning,
    reviewers,
    task_approvals,
    task_blocks,
    task_cards,
    task_claim,
    task_cleanup,
    task_launch,
    task_publish,
    task_recover,
    task_resume,
)
from swfactory.app.task_context import Context
from swfactory.board import merges as board_merges
from swfactory.board import starts as board_starts
from swfactory.board.actions.spec import (
    AGENT,
    REVIEWER,
    TASK_ID,
    Action,
    Params,
    Result,
    agent,
    flag,
    optional,
    task_id,
    text,
    unless_unconfirmed,
)
from swfactory.core.output import FactoryError
from swfactory.store.state import State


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


def _rework(p: Params, ctx: Context) -> Result:
    task = p["task"]
    ci = bool(p["ci"])
    feedback = p["feedback"] or ""
    record = ctx.store.read_task(task)
    previous = task_cards.last_attempt(record)
    lead_agent, explicit_reviewer = p["agent"] or previous.get("agent"), p["reviewer"]
    # a bad choice must fail before the task moves back to In progress
    reviewers.launch_choices(lead_agent, explicit_reviewer, ctx, previous=previous)
    data, warnings = task_recover.rework(task, feedback, ctx, ci=ci)
    try:
        launched, more = task_launch.launch(task, lead_agent, explicit_reviewer, ctx)
    except FactoryError as exc:
        unless_unconfirmed(
            exc,
            f"changes were requested on {task} but its lead agent did not start: "
            f"{exc.message}. Launch it with /factory-build {task}",
        )
        raise
    return {**data, "launch": launched}, warnings + more


def _resume(p: Params, ctx: Context) -> Result:
    relaunch = p["relaunch"]
    return task_resume.resume(p["task"], ctx, relaunch)


def _approve_category(p: Params, ctx: Context) -> Result:
    return task_approvals.approve_category(p["task"], p["category"], p["note"], ctx)


def _check_merge(p: Params, ctx: Context) -> Result:
    return board_merges.check_merge(ctx, p["task"])


def _merge(p: Params, ctx: Context) -> Result:
    return app_pilot.request_merge(ctx, p["task"], changed_by="board")


def _publish(p: Params, ctx: Context) -> Result:
    return task_publish.publish(p["task"], ctx)


def _dismiss_start(p: Params, ctx: Context) -> Result:
    task = p["task"]
    board_starts.dismiss_start(ctx.store.root, task)
    return {"task": task}, []


def _dismiss_merge_warnings(p: Params, ctx: Context) -> Result:
    task = p["task"]
    if ctx.store.read_task(task) is not None:
        def dismiss(state: State) -> State:
            state.pop("merge_warnings", None)
            return state
        ctx.store.update_task(task, dismiss, "dismiss_merge_warnings")
    return {"task": task}, []


def _unblock(p: Params, ctx: Context) -> Result:
    task = p["task"]
    if p["preview"]:
        return task_blocks.unblock_preview(task, ctx), []
    return task_blocks.unblock(task, ctx)


def _recover(p: Params, ctx: Context) -> Result:
    """`task recover` (a preview of it, or `--confirm` with `replace` when the person says the
    previous agent is abandoned), then a new lead launched in the same workspace, as the CLI's
    next step says. `task recover` has no instructions option, so none is taken here."""
    task = p["task"]
    lead_agent = p["agent"]
    if p["preview"]:
        return task_recover.recover_preview(task, ctx, agent=lead_agent), []
    replace = p["replace"]
    record = ctx.store.read_task(task)
    previous = task_cards.last_attempt(record)
    lead_agent, explicit_reviewer = lead_agent or previous.get("agent"), p["reviewer"]
    if record is not None:  # a bad choice must fail before the task is recovered
        reviewers.launch_choices(lead_agent, explicit_reviewer, ctx, previous=previous)
    data, warnings = task_recover.recover(task, True, ctx, replace)
    try:
        launched, more = task_launch.launch(task, lead_agent, explicit_reviewer, ctx)
    except FactoryError as exc:
        unless_unconfirmed(
            exc,
            f"{task} was recovered but its lead agent did not start: {exc.message}. "
            f"Launch it with /factory-build {task}",
        )
        raise
    return {**data, "launch": launched}, warnings + more


def _cleanup(p: Params, ctx: Context) -> Result:
    task = p["task"]
    if p["preview"]:
        return task_cleanup.cleanup_preview(task, ctx), []
    return task_cleanup.cleanup(task, ctx, p["keep"])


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

REWORK_TASK = Action(
    route="/api/tasks/rework",
    fields=(task_id("task"), optional("feedback", limit=4000), flag("ci"), agent("agent"), agent("reviewer")),
    handler=_rework,
    examples=({"task": TASK_ID, "feedback": "fix it"},),
)

RESUME_TASK = Action(
    route="/api/tasks/resume",
    fields=(flag("relaunch"), task_id("task")),
    handler=_resume,
    examples=({"task": TASK_ID}, {"task": TASK_ID, "relaunch": True}),
)

APPROVE_CATEGORY = Action(
    route="/api/tasks/approve-category",
    fields=(task_id("task"), text("category"), text("note")),
    handler=_approve_category,
    examples=({"task": TASK_ID, "category": "bookings", "note": "ok"},),
)

CHECK_MERGE = Action(
    route="/api/tasks/check-merge",
    fields=(task_id("task"),),
    handler=_check_merge,
    examples=({"task": TASK_ID},),
)

MERGE_TASK = Action(
    route="/api/tasks/merge",
    fields=(task_id("task"),),
    handler=_merge,
    locked=False,  # only asks: the engine merges it
    examples=({"task": TASK_ID},),
)

PUBLISH_TASK = Action(
    route="/api/tasks/publish",
    fields=(task_id("task"),),
    handler=_publish,
    examples=({"task": TASK_ID},),
)

DISMISS_START = Action(
    route="/api/tasks/dismiss-start",
    fields=(task_id("task"),),
    handler=_dismiss_start,
    examples=({"task": TASK_ID},),
)

DISMISS_MERGE_WARNINGS = Action(
    route="/api/tasks/dismiss-merge-warnings",
    fields=(task_id("task"),),
    handler=_dismiss_merge_warnings,
    examples=({"task": TASK_ID},),
)

UNBLOCK_TASK = Action(
    route="/api/tasks/unblock",
    fields=(task_id("task"), flag("preview")),
    handler=_unblock,
    examples=({"task": TASK_ID}, {"task": TASK_ID, "preview": True}),
)

RECOVER_TASK = Action(
    route="/api/tasks/recover",
    fields=(task_id("task"), agent("agent"), flag("preview"), flag("replace"), agent("reviewer")),
    handler=_recover,
    examples=({"task": TASK_ID, "preview": True}, {"task": TASK_ID, "replace": True}),
)

CLEANUP_TASK = Action(
    route="/api/tasks/cleanup",
    fields=(task_id("task"), flag("preview"), flag("keep")),
    handler=_cleanup,
    examples=({"task": TASK_ID, "preview": True}, {"task": TASK_ID, "keep": True}),
)

ACTIONS: tuple[Action, ...] = (
    TODO_TASK,
    LAUNCH_TASK,
    REWORK_TASK,
    RESUME_TASK,
    APPROVE_CATEGORY,
    CHECK_MERGE,
    MERGE_TASK,
    PUBLISH_TASK,
    DISMISS_START,
    DISMISS_MERGE_WARNINGS,
    UNBLOCK_TASK,
    RECOVER_TASK,
    CLEANUP_TASK,
)
