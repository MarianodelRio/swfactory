"""Board actions for ideas."""

from __future__ import annotations

from swfactory.app import planning
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import (
    AGENT,
    Action,
    Params,
    Result,
    agent,
    optional,
    optional_str,
    text,
)


def _add(p: Params, ctx: Context) -> Result:
    return planning.add_idea(ctx.store.root, p["text"], p["title"])


def _edit(p: Params, ctx: Context) -> Result:
    body_text = p["text"]
    title = p["title"]
    return planning.edit_idea(ctx.store.root, p["idea"], text=body_text, title=title)


def _drop(p: Params, ctx: Context) -> Result:
    return planning.drop_idea(ctx.store.root, p["idea"])


def _design(p: Params, ctx: Context) -> Result:
    return planning.design_idea(p["idea"], p["agent"], ctx)


ADD_IDEA = Action(
    route="/api/ideas/add",
    fields=(text("text"), optional("title")),
    handler=_add,
    examples=({"text": "new idea", "title": "t"},),
)

EDIT_IDEA = Action(
    route="/api/ideas/edit",
    fields=(optional_str("text"), optional_str("title"), text("idea")),
    handler=_edit,
    examples=({"idea": "I-1", "title": "t", "text": "x"},),
)

DROP_IDEA = Action(
    route="/api/ideas/drop",
    fields=(text("idea"),),
    handler=_drop,
    examples=({"idea": "I-1"},),
)

DESIGN_IDEA = Action(
    route="/api/ideas/design",
    fields=(text("idea"), agent("agent")),
    handler=_design,
    examples=({"idea": "I-1", "agent": AGENT},),
)

ACTIONS: tuple[Action, ...] = (ADD_IDEA, EDIT_IDEA, DROP_IDEA, DESIGN_IDEA)
