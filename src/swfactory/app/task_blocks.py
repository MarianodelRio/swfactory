"""Task checkpoints, blocks, redesign requests and unblocking.

Raises FactoryError with these codes:
- invalid_transition (EXIT_PRECONDITION): the action is not allowed from the task's state.
- task_not_found (EXIT_PRECONDITION): no approved change has a task with that id.
- task_not_started (EXIT_PRECONDITION): the task has no state yet (it was never claimed).
- approval_not_valid (EXIT_PRECONDITION): unblock while the change's approval is not valid.
- change_not_found (EXIT_PRECONDITION): redesign when the change folder is missing.
- usage_error (EXIT_USAGE): invalid `--suggest` value or invalid redesign reason.
"""

from __future__ import annotations

import copy
from typing import Any, cast

from swfactory.app import planning, run_control, task_cards, task_catalog
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError
from swfactory.domain import design_model, task_states
from swfactory.domain.records import TaskBlockedSuggestion
from swfactory.store import runs
from swfactory.store.state import State, now

BLOCK_SUGGESTIONS = ("continue", "set_aside", "change_design")


def checkpoint(task_id: str, done: str, next_step: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Record progress and hand over the person's unread notes, marking them read. A pause note
    moves the task to `blocked` (`paused`)."""
    task, _ = task_catalog.started_task(task_id, ctx)
    delivered: list[dict[str, Any]] = []

    def apply(state: State) -> State:
        task_states.require(state, task_states.WORKING, "checkpoint")
        state["last_checkpoint"] = {"at": now(), "done": [done], "next": next_step}
        return task_states.deliver_notes(state, delivered)

    record = ctx.store.update_task(task_id, apply, "checkpoint")
    paused = record["state"] == "blocked"
    data = {"task": task_id, "state": record["state"], "notes": delivered, "paused": paused}
    if paused:
        data["message"] = "paused by the person: stop here; they continue with swfactory task unblock"
    return data, task_cards.card(task, record, ctx)


def block(task_id: str, reason: str, ctx: Context, suggest: str | None = None) -> tuple[dict[str, Any], list[str]]:
    if suggest is not None and suggest not in BLOCK_SUGGESTIONS:
        raise FactoryError("usage_error", f"--suggest must be one of {', '.join(BLOCK_SUGGESTIONS)}", EXIT_USAGE)
    task, _ = task_catalog.started_task(task_id, ctx)

    def apply(state: State) -> State:
        updated = task_states.transition(state, "block", reason=reason)
        if suggest is not None:
            updated["blocked_suggestion"] = cast(TaskBlockedSuggestion, suggest)
        return updated

    record = ctx.store.update_task(task_id, apply, "block")
    return {"task": task_id, "state": "blocked", "reason": reason,
            "suggestion": suggest}, task_cards.card(task, record, ctx)


def redesign(task_id: str, reason: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Ask the change's designer to revise the design and keep the task blocked with
    `design_change_requested` until the new design is approved."""
    problem = run_control.check_text(reason)
    if problem:
        raise FactoryError("usage_error", problem, EXIT_USAGE)
    task, record = task_catalog.started_task(task_id, ctx)
    task_states.require(record, ("in_progress", "blocked"), "redesign")
    if record["state"] == "blocked" and record.get("blocked_reason") == task_states.REASON:
        task_states.reject(record, "redesign", "it is blocked by a usage limit")
    change = str(task["change"])
    folder = design_model.change_folder(ctx.changes_dir, change)
    if folder is None:
        raise FactoryError("change_not_found", f"there is no change {change}", EXIT_PRECONDITION)

    approval = design_model.approval_of(folder)
    designer, warnings = planning.request_redesign(change, task_id, reason, ctx)

    def apply(state: State) -> State:
        if state["state"] == "blocked":
            updated = copy.deepcopy(state)
            updated["blocked_reason"] = task_states.DESIGN_CHANGE_REQUESTED
            updated.pop("blocked_suggestion", None)
        else:
            updated = task_states.transition(state, "block", reason=task_states.DESIGN_CHANGE_REQUESTED)
        updated["blocked_detail"] = reason
        updated["redesign_from"] = approval.get("design_digest") if approval else None
        return updated

    updated = ctx.store.update_task(task_id, apply, "redesign")
    warnings += task_cards.card(task, updated, ctx)
    return {
        "task": task_id,
        "state": "blocked",
        "reason": task_states.DESIGN_CHANGE_REQUESTED,
        "designer": designer,
    }, warnings


def unblock(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Return a blocked task to its previous state, only while the change's approval is valid."""
    task, _ = task_catalog.started_task(task_id, ctx)
    if not task["approved"]:
        message = f"{task['change']} is awaiting approval: approve the design again before unblocking"
        raise FactoryError("approval_not_valid", message, EXIT_PRECONDITION)
    def apply(state: State) -> State:
        review_stop = state["blocked_reason"] == task_states.REVIEW_NOT_CONVERGING
        state = task_states.transition(state, "unblock")
        if review_stop:
            state["review_period"] = state.get("review_period", 0) + 1
            state["review_diagnosis"] = None
        return state

    record = ctx.store.update_task(task_id, apply, "unblock")
    return {"task": task_id, "state": record["state"]}, task_cards.card(task, record, ctx)


def unblock_preview(task_id: str, ctx: Context) -> dict[str, Any]:
    """What `unblock` would do, for the board to show before the person agrees: where the task
    returns to, what else changes, and `refusal` when it would be refused now. Changes nothing."""
    task, record = task_catalog.started_task(task_id, ctx)
    task_states.require(record, ("blocked",), "unblock")
    reason, returns_to = record["blocked_reason"], record["blocked_from"]
    refusal: dict[str, str] | None = None
    if not task["approved"]:
        refusal = {"code": "approval_not_valid",
                   "message": f"{task['change']} is awaiting approval: approve the design again before unblocking"}
    liveness = runs.liveness_of(ctx.store.root, record["attempts"][-1].get("run"))
    steps = [f"Return the task to '{returns_to}'."]
    if reason == task_states.REVIEW_NOT_CONVERGING:
        steps.append("The reviews count again from zero: a new review period starts.")
    steps.append("Nothing is launched: " + (
        "its agent is still running; tell it in its terminal to continue." if liveness == "alive"
        else "its agent is not running; recover the task afterwards to start a new one."))
    return {"task": task_id, "state": record["state"], "blocked_reason": reason, "returns_to": returns_to,
            "approved": task["approved"], "liveness": liveness, "refusal": refusal, "steps": steps}
