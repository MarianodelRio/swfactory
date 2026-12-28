"""Board actions for designs / changes."""

from __future__ import annotations

from swfactory.app import design, planning, run_control
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import (
    CHANGE_ID,
    Action,
    Params,
    Result,
    change_id,
    expect_event_at,
    flag,
    optional,
    raw_text,
    text,
)
from swfactory.core.output import FactoryError


def _approve(p: Params, ctx: Context) -> Result:
    change = p["change"]
    confirm = p["confirm"]
    planning.refuse_if_revising(ctx.store.root, change)  # its designer is still editing it
    data, warnings = design.approve(
        change, ctx.changes_dir, f"approve {change} (board)", "board", ctx.main_checkout, ctx.store, confirm,
    )
    return data, warnings + planning.finish_approval(ctx.store.root, change)


def _reject(p: Params, ctx: Context) -> Result:
    """Reject a design with the reason typed on the board (as `design reject`, recorded as `board`),
    then stop its designer if it is still running."""
    change = p["change"]
    reason = p["reason"]
    data, warnings = design.reject(change, ctx.changes_dir, reason, ctx.main_checkout, ctx.store.root, "board")
    try:
        found = planning.read(ctx.store.root).get("designers")
    except FactoryError:  # the rejection is done; with no planning file there is no designer to stop
        found = None
    holder = found.get(change) if isinstance(found, dict) else None
    run = holder.get("run") if isinstance(holder, dict) else None
    stopped = False
    if isinstance(run, str) and run:
        stopped = run_control.stop(ctx.store.root, run)
        if not stopped:
            warnings.append(f"{change} was rejected but its designer ({run}) could not be stopped: close its terminal")
    return {**data, "designer_stopped": stopped}, warnings


def _request_changes(p: Params, ctx: Context) -> Result:
    """Ask the designer of a design waiting for approval to change it. The text goes on as it came
    and is never in the answer or in an error."""
    body_text = p["text"]
    fresh = p["fresh"]
    event_at = p["expect"]
    sent, warnings = planning.request_changes(p["change"], body_text, fresh, ctx, event_at)
    return {k: sent[k] for k in ("change", "run", "mode", "new_run", "command") if k in sent}, warnings


def _set_group(p: Params, ctx: Context) -> Result:
    return planning.set_group(p["change"], p["group"], ctx)


APPROVE_DESIGN = Action(
    route="/api/changes/approve",
    fields=(change_id("change"), flag("confirm")),
    handler=_approve,
    examples=({"change": CHANGE_ID}, {"change": CHANGE_ID, "confirm": True}),
)

REJECT_DESIGN = Action(
    route="/api/changes/reject",
    fields=(change_id("change"), text("reason")),
    handler=_reject,
    examples=({"change": CHANGE_ID, "reason": "no"},),
)

REQUEST_CHANGES = Action(
    route="/api/changes/request-changes",
    locked=False,
    fields=(raw_text("text"), flag("fresh"), expect_event_at("expect"), text("change")),
    handler=_request_changes,
    examples=({"change": CHANGE_ID, "text": "fix it"},),
)

SET_GROUP = Action(
    route="/api/changes/group",
    fields=(text("change"), optional("group")),
    handler=_set_group,
    examples=({"change": CHANGE_ID, "group": "grp"},),
)

ACTIONS: tuple[Action, ...] = (APPROVE_DESIGN, REJECT_DESIGN, REQUEST_CHANGES, SET_GROUP)
