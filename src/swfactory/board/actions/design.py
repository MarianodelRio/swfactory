"""Board actions for designs / changes."""

from __future__ import annotations

from swfactory.app import design, planning
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import (
    CHANGE_ID,
    Action,
    Params,
    Result,
    change_id,
    flag,
    optional,
    text,
)


def _approve(p: Params, ctx: Context) -> Result:
    change = p["change"]
    confirm = p["confirm"]
    planning.refuse_if_revising(ctx.store.root, change, allow_own_run=False)  # its designer is still editing it
    data, warnings = design.approve(
        change, ctx.changes_dir, f"approve {change} (board)", "board", ctx.main_checkout, ctx.store, confirm,
    )
    return data, warnings + planning.finish_approval(ctx.store.root, change)


def _set_group(p: Params, ctx: Context) -> Result:
    return planning.set_group(p["change"], p["group"], ctx)


APPROVE_DESIGN = Action(
    route="/api/changes/approve",
    fields=(change_id("change"), flag("confirm")),
    handler=_approve,
    examples=({"change": CHANGE_ID}, {"change": CHANGE_ID, "confirm": True}),
)

SET_GROUP = Action(
    route="/api/changes/group",
    fields=(text("change"), optional("group")),
    handler=_set_group,
    examples=({"change": CHANGE_ID, "group": "grp"},),
)

ACTIONS: tuple[Action, ...] = (APPROVE_DESIGN, SET_GROUP)
