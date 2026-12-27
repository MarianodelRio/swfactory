"""Pilot action execution through the exact same app handlers used by the CLI and board.

Every task mutation uses `TaskStore(state_dir, {"via": "pilot"})` so History records "by the pilot".
Never imports approval, unblock, recover, cleanup, finish, reply, or mark_merged workflows;
`task_recover` is used only via `rework(..., ci=True)`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from swfactory.app import (
    reviewers,
    task_cards,
    task_claim,
    task_launch,
    task_publish,
    task_recover,
    task_resume,
)
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import pilot as domain_pilot
from swfactory.store.state import TaskStore

ACTIONS = domain_pilot.ACTIONS
PILOT_LEAD_NOTE = "Pilot mode: when finished, do not ask to publish; end your turn."


def execute_action(
    action: str,
    task_id: str,
    ctx: Context,
    pilot_state: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Run one Pilot action through the exact same app functions used by the CLI/board."""
    pilot_ctx = Context(ctx.main_checkout, TaskStore(ctx.store.root, {"via": "pilot"}))
    if ctx._accounts is not None:
        pilot_ctx.use_accounts(ctx._accounts)
    if ctx.known_base() is not None:
        pilot_ctx.use_base(ctx.known_base() or "")

    if action == "start":
        lead = pilot_state.get("lead") or None
        reviewer = pilot_state.get("reviewer") or None
        reviewers.launch_choices(lead, reviewer, pilot_ctx)
        _, warnings = task_claim.claim(task_id, pilot_ctx)
        data, more = task_launch.launch(task_id, lead, reviewer, pilot_ctx, note=PILOT_LEAD_NOTE)
        return data, warnings + more
    if action == "resume":
        return task_resume.resume(task_id, pilot_ctx, relaunch=False)
    if action == "publish":
        return task_publish.publish(task_id, pilot_ctx, wait_ci=0)
    if action == "merge":
        return task_publish.publish(task_id, pilot_ctx, wait_ci=0, merge=True)
    if action == "ci_fix":
        record = pilot_ctx.store.read_task(task_id)
        previous = task_cards.last_attempt(record)
        lead_agent = previous.get("agent") or pilot_state.get("lead") or None
        explicit_reviewer = pilot_state.get("reviewer") or None
        reviewers.launch_choices(lead_agent, explicit_reviewer, pilot_ctx, previous=previous)
        data, warnings = task_recover.rework(task_id, "", pilot_ctx, ci=True)
        launched, more = task_launch.launch(
            task_id, lead_agent, explicit_reviewer, pilot_ctx, note=PILOT_LEAD_NOTE,
        )
        return {**data, "launch": launched}, warnings + more
    raise FactoryError("not_supported", f"Pilot action '{action}' is not supported", EXIT_PRECONDITION)
