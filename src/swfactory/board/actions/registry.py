"""Board action registry and dispatcher."""

from __future__ import annotations

from typing import Any

from swfactory.app.task_context import Context
from swfactory.board.actions import config, design, idea, improve, pilot, run, task
from swfactory.board.actions.spec import Action, Params, Result
from swfactory.core.output import EXIT_USAGE, FactoryError

_ORDERED: tuple[Action, ...] = (
    design.APPROVE_DESIGN,
    design.SET_GROUP,
    task.TODO_TASK,
    task.LAUNCH_TASK,
    task.APPROVE_CATEGORY,
    run.FOCUS_TERMINAL,
    run.STOP_RUN,
    task.MERGE_TASK,
    idea.ADD_IDEA,
    idea.EDIT_IDEA,
    idea.DROP_IDEA,
    idea.DESIGN_IDEA,
    improve.IMPROVE_START,
    pilot.PILOT_MODE,
    pilot.PILOT_PAUSE,
    config.CONFIG_SET,
    config.AGENTS_SET,
)


def _by_route(actions: tuple[Action, ...]) -> dict[str, Action]:
    by_route: dict[str, Action] = {}
    for action in actions:
        if action.route in by_route:
            raise ValueError(f"duplicate board action route: {action.route}")
        by_route[action.route] = action
    return by_route


ACTIONS: dict[str, Action] = _by_route(_ORDERED)


def act(route: str, body: dict[str, Any], ctx: Context) -> Result:
    """Run one board action; a bad or impossible request is a FactoryError, like in the CLI."""
    action = ACTIONS.get(route)
    if action is None:
        raise FactoryError("action_unknown", f"no board action {route}", EXIT_USAGE)
    return action.handler(Params(action.fields, body), ctx)
