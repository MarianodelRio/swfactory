"""Board actions for agent runs and terminals."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from swfactory.app import planning, run_control, spawn, task_cards, task_launch
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import TASK_ID, Action, Params, Result, task_id, text
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import runs


def _focus_terminal(p: Params, ctx: Context) -> Result:
    """Bring a run's terminal (or that of a task's lead, or of an idea's designer) to the front,
    where the person answers the agent in its terminal. The terminal is the one the run was opened
    in; a record from before runs has its handle."""
    holder: Mapping[str, Any]
    if p.has("run"):
        subject = p["run"]
        holder = {"run": subject}
    elif p.has("idea"):
        idea_id = p["idea"]
        idea = next(
            (
                i
                for i in planning.read(ctx.store.root).get("ideas") or []
                if str(i.get("id")).lower() == idea_id.lower()
            ),
            None,
        )
        holder = (idea.get("designing") if idea is not None else None) or {}
        subject = idea_id
    else:
        subject = p["task"]
        holder = task_cards.last_attempt(ctx.store.read_task(subject))
    run = runs.read(ctx.store.root, str(holder["run"])) if holder.get("run") else None
    handle = runs.terminal_ref(ctx.store.root, holder.get("run")) or holder.get("terminal")
    terminal = run.get("terminal") if run else None
    opener = terminal.get("opener") if terminal else None
    if not handle and opener != "manual":
        raise FactoryError("terminal_unknown", f"no agent terminal is known for {subject}", EXIT_PRECONDITION)
    focused, message = spawn.focus(run, str(handle) if handle else None)
    shown = {"terminal": handle, "focused": focused, "opener": opener or "orca", "message": message}
    if opener == "manual" and run:
        shown["command"] = spawn.command_for(run)
    return shown, []


def _stop_run(p: Params, ctx: Context) -> Result:
    """Stop one supervised run's agent; refuse if it is still alive afterwards."""
    run_id = p["run"]
    if runs.read(ctx.store.root, run_id) is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION)
    if not run_control.stop(ctx.store.root, run_id):
        raise FactoryError(
            "terminal_still_open", f"{run_id} could not be stopped: close its terminal", EXIT_PRECONDITION
        )
    return {"run": run_id, "stopped": True}, []


def _open_run(p: Params, ctx: Context) -> Result:
    return task_launch.open_run(p["run"], ctx)


FOCUS_TERMINAL = Action(
    route="/api/terminal",
    fields=(text("run"), text("idea"), task_id("task")),
    handler=_focus_terminal,
    examples=({"run": "r1"}, {"idea": "I-1"}, {"task": TASK_ID}),
)

STOP_RUN = Action(
    route="/api/runs/stop",
    fields=(text("run"),),
    handler=_stop_run,
    examples=({"run": "r1"},),
)

OPEN_RUN = Action(
    route="/api/runs/open",
    fields=(text("run"),),
    handler=_open_run,
    examples=({"run": "r1"},),
)

ACTIONS: tuple[Action, ...] = (FOCUS_TERMINAL, STOP_RUN, OPEN_RUN)
