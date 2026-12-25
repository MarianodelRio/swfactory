"""Board action for the usage analysis (`/factory-improve`)."""

from __future__ import annotations

from swfactory import improve_run
from swfactory.board_actions.spec import AGENT, Action, Params, Result, agent, flag, optional
from swfactory.task_context import Context


def _start(p: Params, ctx: Context) -> Result:
    return improve_run.start(p["since"], p["all"], p["agent"], ctx)


IMPROVE_START = Action(
    route="/api/improve/start",
    fields=(optional("since"), flag("all"), agent("agent")),
    handler=_start,
    examples=({"since": "2026-12-01", "agent": AGENT}, {"all": True}),
)
