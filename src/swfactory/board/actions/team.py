"""Board actions for Team replies and task notes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from swfactory.app.agents import run_control, team_messages
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import Action, Params, Result, text
from swfactory.core.output import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_PRECONDITION,
    EXIT_UNAVAILABLE,
    EXIT_USAGE,
    FactoryError,
)
from swfactory.store import runs

_FIXED_ERRORS: dict[str, tuple[int, str]] = {
    "usage_error": (EXIT_USAGE, "Invalid request."),
    "run_not_found": (EXIT_PRECONDITION, "Run not found."),
    "task_not_found": (EXIT_PRECONDITION, "Task not found."),
    "reply_stale": (EXIT_CONFLICT, "The run changed. Refresh Team before trying again."),
    "agent_busy": (EXIT_CONFLICT, "The agent is busy. Wait until it stops or leave a note."),
    "role_not_replyable": (EXIT_CONFLICT, "This run cannot receive replies."),
    "needs_terminal": (EXIT_CONFLICT, "This run needs attention in its terminal."),
    "session_unknown": (EXIT_CONFLICT, "The run has no known session to resume."),
    "reply_unsafe": (EXIT_CONFLICT, "This message cannot be passed safely here. Use the terminal."),
    "reply_unsupported": (EXIT_CONFLICT, "This run's launcher does not support board replies. Use the terminal."),
    "launcher_ended": (EXIT_CONFLICT, "The run's launcher is ending. Refresh Team before trying again."),
    "task_not_started": (EXIT_CONFLICT, "The task has not been started."),
    "note_unavailable": (EXIT_CONFLICT, "Notes are only available while the task lead is working."),
    "run_unreachable": (EXIT_UNAVAILABLE, "The run could not be reached. Refresh Team and try again."),
    "terminal_unavailable": (EXIT_UNAVAILABLE, "No terminal is available to open the replacement run."),
    "could_not_confirm": (
        EXIT_UNAVAILABLE,
        "Could not confirm delivery. Refresh Team before trying again; your draft was kept.",
    ),
    "control_refused": (EXIT_ERROR, "The run's launcher refused the request."),
    "launch_failed": (EXIT_ERROR, "Failed to launch the replacement run."),
    "unexpected_error": (EXIT_ERROR, "Unexpected error while sending."),
}

_CODE_REMAP: dict[str, str] = {
    "invalid_run_id": "usage_error",
    "no_graphical_session": "terminal_unavailable",
    "orca_unavailable": "terminal_unavailable",
    "opener_unavailable": "terminal_unavailable",
    "launch_unconfirmed": "could_not_confirm",
}


def _validate_run_id(run_id: str) -> str:
    if not runs.RUN_ID.fullmatch(run_id):
        raise FactoryError("usage_error", "Invalid run ID.", EXIT_USAGE)
    return run_id


def _validate_text(value: str) -> str:
    problem = run_control.check_text(value)
    if problem:
        raise FactoryError("usage_error", "Invalid message text.", EXIT_USAGE)
    return value


def _map_error(exc: FactoryError) -> FactoryError:
    if exc.unconfirmed:
        code = "could_not_confirm"
    else:
        code = _CODE_REMAP.get(exc.code, exc.code)
    if code not in _FIXED_ERRORS:
        code = "unexpected_error"
    exit_code, message = _FIXED_ERRORS[code]
    return FactoryError(code, message, exit_code)


def _run_team_action(p: Params, ctx: Context, fn: Callable[[Context, str, str, str], dict[str, Any]]) -> Result:
    run_id = _validate_run_id(p["run"])
    expect = p["expect"]
    body_text = _validate_text(p["text"])
    try:
        return fn(ctx, run_id, expect, body_text), []
    except FactoryError as exc:
        raise _map_error(exc) from exc


def _reply(p: Params, ctx: Context) -> Result:
    return _run_team_action(p, ctx, team_messages.send_reply)


def _note(p: Params, ctx: Context) -> Result:
    return _run_team_action(p, ctx, team_messages.send_note)


REPLY = Action(
    route="/api/team/reply",
    fields=(text("run"), text("expect"), text("text", limit=run_control.REPLY_LIMIT)),
    handler=_reply,
    examples=({"run": "R-101", "expect": "v1:03d2aca2", "text": "Include invalid rows."},),
    locked=False,
)

NOTE = Action(
    route="/api/team/note",
    fields=(text("run"), text("expect"), text("text", limit=run_control.REPLY_LIMIT)),
    handler=_note,
    examples=({"run": "R-101", "expect": "v1:03d2aca2", "text": "Check the imports."},),
)
