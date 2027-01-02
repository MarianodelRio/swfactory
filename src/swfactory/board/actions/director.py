"""Board action for starting the read-only Director."""

from __future__ import annotations

from swfactory.app.agents import director, run_control
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import AGENT, Action, Params, Result, agent, optional


def _start(p: Params, ctx: Context) -> Result:
    return director.start(ctx, agent=p["agent"], question=p["text"])


DIRECTOR_START = Action(
    route="/api/director/start",
    fields=(agent("agent"), optional("text", limit=run_control.REPLY_LIMIT)),
    handler=_start,
    examples=({}, {"agent": AGENT, "text": "What is stuck and why?"}),
)
