"""Pilot action execution through the exact same app handlers used by the CLI and board.

Every task mutation uses `TaskStore(state_dir, {"via": "pilot"})` so History records "by the pilot".
Never imports approval, unblock, recover, cleanup, finish, reply, or mark_merged workflows;
`task_recover` is used only via `rework(..., ci=True)`.
"""

from __future__ import annotations

from typing import Any

from swfactory.app.review import reviewers
from swfactory.app.task import cards as task_cards
from swfactory.app.task import claim as task_claim
from swfactory.app.task import launch as task_launch
from swfactory.app.task import publish as task_publish
from swfactory.app.task import recover as task_recover
from swfactory.app.task import resume as task_resume
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import pilot as domain_pilot
from swfactory.store.state import State, TaskStore

ACTIONS = domain_pilot.ACTIONS


def execute_action(
    action: str,
    task_id: str,
    ctx: Context,
) -> tuple[dict[str, Any], list[str]]:
    """Run one Pilot action through the exact same app functions used by the CLI/board."""
    pilot_ctx = Context(ctx.main_checkout, TaskStore(ctx.store.root, {"via": "pilot"}))
    if (accounts := ctx.known_accounts()) is not None:
        pilot_ctx.use_accounts(accounts)
    if (base := ctx.known_base()) is not None:
        pilot_ctx.use_base(base)

    if action == "start":
        reviewers.launch_choices(None, None, pilot_ctx)  # a bad choice claims nothing
        _, warnings = task_claim.claim(task_id, pilot_ctx)
        data, more = _launch(task_id, None, pilot_ctx)
        return data, warnings + more
    if action == "resume":
        return task_resume.resume(task_id, pilot_ctx, relaunch=False)
    if action == "merge":
        return task_publish.publish(task_id, pilot_ctx, wait_ci=0, merge=True)
    if action == "ci_fix":
        record = pilot_ctx.store.read_task(task_id)
        previous = task_cards.last_attempt(record)
        lead_agent = previous.get("agent")
        reviewers.launch_choices(lead_agent, None, pilot_ctx, previous=previous)
        data, warnings = task_recover.rework(task_id, "", pilot_ctx, ci=True)
        try:
            launched, more = _launch(task_id, lead_agent, pilot_ctx)
        except FactoryError as exc:
            if exc.code == "lead_not_started":
                _give_back_ci_fix(task_id, pilot_ctx)  # no agent ever saw the failure
            raise
        return {**data, "launch": launched}, warnings + more
    raise FactoryError("not_supported", f"Pilot action '{action}' is not supported", EXIT_PRECONDITION)


# Launch errors that do not leave the task without a lead: another one has it, or one may have started.
_LAUNCH_AS_IS = frozenset({"launch_unconfirmed", "already_launched", "task_claimed", "invalid_transition"})


def _launch(task_id: str, lead: str | None, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Launch the lead of a task just claimed or reworked; `lead_not_started` when it is left without one."""
    try:
        return task_launch.launch(task_id, lead, None, ctx)
    except FactoryError as exc:
        if exc.code in _LAUNCH_AS_IS:
            raise
        message = f"its lead agent did not start: {exc.message}. Launch it with /factory-build {task_id}"
        raise FactoryError("lead_not_started", message, EXIT_PRECONDITION) from exc


def _give_back_ci_fix(task_id: str, ctx: Context) -> None:
    def apply(state: State) -> State:
        state.pop("ci_fix", None)
        return state

    ctx.store.update_task(task_id, apply, "ci_fix_not_started")
