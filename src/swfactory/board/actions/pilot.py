"""Board actions for Pilot execution mode and pause/continue."""

from __future__ import annotations

from typing import Any

from swfactory.app import pilot as app_pilot
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import Action, Field, Params, Result, flag, task_id, text
from swfactory.core.output import EXIT_USAGE, FactoryError


def _optional_int(name: str) -> Field:
    def _read(body: dict[str, Any]) -> int | None:
        value = body.get(name)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise FactoryError("usage_error", f"'{name}' must be an integer", EXIT_USAGE)
        return value

    return Field(name, _read)


def _required_flag(name: str) -> Field:
    def _read(body: dict[str, Any]) -> bool:
        value = body.get(name)
        if not isinstance(value, bool):
            raise FactoryError("usage_error", f"'{name}' must be true or false", EXIT_USAGE)
        return value

    return Field(name, _read)


def _set_mode(p: Params, ctx: Context) -> Result:
    return app_pilot.set_mode(
        ctx,
        p["mode"],
        max_running=p["max_running"],
        quota_threshold=p["quota_threshold"],
        confirm=p["confirm"],
        changed_by="board",
    )


def _set_paused(p: Params, ctx: Context) -> Result:
    return app_pilot.set_paused(ctx, p["paused"], changed_by="board")


def _retry(p: Params, ctx: Context) -> Result:
    return app_pilot.retry(ctx, p["task"], changed_by="board")


PILOT_MODE = Action(
    route="/api/pilot/mode",
    fields=(text("mode"), _optional_int("max_running"), _optional_int("quota_threshold"), flag("confirm")),
    handler=_set_mode,
    locked=False,  # only pilot.json (its own mutex): never waits for a running action
    examples=({"mode": "copilot"}, {"mode": "autopilot", "confirm": True, "max_running": 2, "quota_threshold": 90}),
)

PILOT_PAUSE = Action(
    route="/api/pilot/pause",
    fields=(_required_flag("paused"),),
    handler=_set_paused,
    locked=False,
    examples=({"paused": True}, {"paused": False}),
)

PILOT_RETRY = Action(
    route="/api/pilot/retry",
    fields=(task_id(),),
    handler=_retry,
    examples=({"task": "CHG-0001-01"},),
    locked=False,
)

ACTIONS: tuple[Action, ...] = (PILOT_MODE, PILOT_PAUSE, PILOT_RETRY)
