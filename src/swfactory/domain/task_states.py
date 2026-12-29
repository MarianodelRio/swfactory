"""The task state machine: the states a task moves through and the reasons it is blocked for.

Raises FactoryError `invalid_transition` (EXIT_PRECONDITION): the action is not allowed from the
task's state.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any, NoReturn, cast

from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain.records import TaskRecord, TaskState

State = TaskRecord

# Reasons for `blocked` that the CLI sets itself; any other text comes from `task block --reason`.
PAUSED = "paused"
DESIGN_CHANGED = "design_changed"
DESIGN_CHANGE_REQUESTED = "design_change_requested"
DESIGN_BLOCK_REASONS = (DESIGN_CHANGED, DESIGN_CHANGE_REQUESTED)
REVIEW_NOT_CONVERGING = "review_not_converging"
# What `task block --suggest` may propose to the person.
BLOCK_SUGGESTIONS = ("continue", "set_aside", "change_design")
# States whose lead agent must still be running: liveness is checked and recover is allowed.
WORKING = ("in_progress", "in_review")
USAGE_LIMIT = "usage_limit"
UNFINISHED_RUNS = ("reserved", "running", "launch_unknown")

# (state, action) -> next state. `block` records the previous state in
# `blocked_from`; `unblock` and `reapprove` return to it. The callers check the conditions
# that are not about states: a valid approval for `unblock`, liveness for `recover`.
TRANSITIONS: dict[tuple[str, str], str] = {
    ("ready", "claim"): "in_progress",  # swfactory task claim
    ("interrupted", "recover"): "in_progress",  # swfactory task recover --confirm
    ("in_progress", "recover"): "in_progress",  # only when liveness is unknown
    ("in_review", "recover"): "in_progress",  # also only when unknown; the new lead reviews again
    ("blocked", "recover"): "in_progress",  # a new agent takes over (not for design_changed)
    ("interrupted", "resume"): "in_progress",  # swfactory task resume: continue the lead's session
    ("in_progress", "resume"): "in_progress",  # lead run finished before status marked it interrupted
    ("in_review", "resume"): "in_review",  # its reviews go on, and count
    ("in_progress", "submit"): "in_review",  # swfactory task review
    ("in_progress", "finish"): "to_merge",  # swfactory task finish (closing gates)
    ("in_review", "finish"): "to_merge",
    ("to_merge", "merged"): "done",  # sync saw it in the base branch, or the person said so
    ("to_merge", "rework"): "in_progress",  # swfactory task rework: the person requests changes
    ("done", "unmerged"): "to_merge",  # a task finished before `to_merge` existed, not merged yet
    ("in_progress", "block"): "blocked",  # task block, a read pause note, a design change
    ("in_review", "block"): "blocked",  # also a review that does not converge
    ("interrupted", "block"): "blocked",  # a design change
    ("in_progress", "interrupt"): "interrupted",  # status/recover: the lead agent finished
    ("in_review", "interrupt"): "interrupted",  # before finish, while the reviews run
}
RETURNS = {"unblock", "reapprove"}
# States that a design change blocks.
BLOCKED_BY_DESIGN_CHANGE = ("in_progress", "in_review", "interrupted")


def transition(task: State, action: str, current: str | None = None, reason: str | None = None) -> State:
    """Return a copy of `task` after `action`. `current` is the computed state (`pending` or
    `ready`) of a task that has no stored state yet; a stored state always wins."""
    state: str = task["state"] or current or ""
    result = copy.deepcopy(task)

    if state == "blocked" and action in (*RETURNS, "recover") and task.get("blocked_reason") == USAGE_LIMIT:
        # The limit it comes back from is not applied again; only a later one is.
        limit = task.get("limit")
        result["limit_ack"] = limit.get("seen_at") if limit else None
        result["limit"] = None

    if action in RETURNS and state == "blocked":
        if action == "reapprove" and task["blocked_reason"] not in DESIGN_BLOCK_REASONS:
            reject(task, action, f"it is blocked for '{task['blocked_reason']}', not by a design change")
        result["state"] = task["blocked_from"]
        result["blocked_reason"] = None
        result["blocked_from"] = None
        result.pop("blocked_suggestion", None)
        result.pop("blocked_detail", None)
        result.pop("redesign_from", None)
        return result

    target = TRANSITIONS.get((state, action))
    if target is None:
        reject(task, action, f"not allowed from '{state}'")
    if state == "blocked" and action == "recover":
        if task["blocked_reason"] in DESIGN_BLOCK_REASONS:
            reject(task, action, "it is blocked by a design change: approve the design again first")
        result["blocked_reason"] = None
        result["blocked_from"] = None
        result.pop("blocked_suggestion", None)
        result.pop("blocked_detail", None)
    if action == "block":
        if not reason:
            reject(task, action, "a reason is required")
        result["blocked_reason"] = reason
        result["blocked_from"] = cast(TaskState, state)
        result.pop("blocked_suggestion", None)
        result.pop("blocked_detail", None)
    result["state"] = cast(TaskState, target)
    return result


def reject(task: State, action: str, why: str) -> NoReturn:
    message = f"cannot {action} {task['task']}: {why}"
    if task.get("state") == "blocked" and action not in ("unblock", "reapprove", "recover", "block"):
        message += (f" (blocked: {task.get('blocked_reason')}). If the person resumed the work, they unblock it "
                    f"first: swfactory task unblock {task['task']}")
    blocked = task.get("state") == "blocked" and action not in ("unblock", "reapprove", "recover", "block")
    command = "unblock" if blocked else "show"
    raise FactoryError("invalid_transition", message, EXIT_PRECONDITION,
                       next=f"swfactory task {command} {task['task']}")


def require(task: State, states: tuple[str, ...], action: str) -> None:
    if task["state"] not in states:
        reject(task, action, f"it is {task['state']}")


def if_state(states: tuple[str, ...], action: str, reason: str | None) -> Callable[[State], State]:
    """A transition applied inside the task lock only if the state is still one of `states`."""

    def apply(task: State) -> State:
        if task["state"] not in states:
            return task
        if action == "reapprove" and task["blocked_reason"] not in DESIGN_BLOCK_REASONS:
            return task
        return transition(task, action, reason=reason)

    return apply


def deliver_notes(state: State, delivered: list[dict[str, Any]]) -> State:
    """Mark the unread notes as read, adding them to `delivered`; a pause note blocks the task."""
    unread = [n for n in state["notes"] if not n["read"]]
    for note in unread:
        note["read"] = True
    delivered.extend(dict(n) for n in unread)
    if any(n.get("pause") for n in unread):
        return transition(state, "block", reason=PAUSED)
    return state


def limited(record: State | None) -> bool:
    return record is not None and record["state"] == "blocked" and record["blocked_reason"] == USAGE_LIMIT
