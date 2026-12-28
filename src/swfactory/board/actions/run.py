"""Board actions for agent runs and terminals."""

from __future__ import annotations

from swfactory.app import run_control, spawn
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import Action, Params, Result, text
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import runs


def _focus_terminal(p: Params, ctx: Context) -> Result:
    """Bring a run's terminal to the front, where the person answers the agent. The terminal is the
    one the run was opened in."""
    run_id = p["run"]
    run = runs.read(ctx.store.root, run_id)
    handle = runs.terminal_ref(ctx.store.root, run_id)
    terminal = run.get("terminal") if run else None
    opener = terminal.get("opener") if terminal else None
    if not handle and opener != "manual":
        raise FactoryError("terminal_unknown", f"no agent terminal is known for {run_id}", EXIT_PRECONDITION)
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


FOCUS_TERMINAL = Action(
    route="/api/terminal",
    fields=(text("run"),),
    handler=_focus_terminal,
    examples=({"run": "r1"},),
)

STOP_RUN = Action(
    route="/api/runs/stop",
    fields=(text("run"),),
    handler=_stop_run,
    examples=({"run": "r1"},),
)

ACTIONS: tuple[Action, ...] = (FOCUS_TERMINAL, STOP_RUN)
