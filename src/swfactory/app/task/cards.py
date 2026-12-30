"""Task card summaries and workspace host card updates."""

from __future__ import annotations

from typing import Any

from swfactory.adapters import hosts, names
from swfactory.app import activity, task_context
from swfactory.app.review import status as review_status
from swfactory.app.task_context import Context
from swfactory.domain import limit_text, task_states
from swfactory.domain.records import ReworkEntry
from swfactory.store import runs
from swfactory.store.state import State


def last_attempt(record: State | None) -> dict[str, Any]:
    """The task's current attempt; {} before the first one."""
    attempts = (record.get("attempts") if record else None) or []
    return dict(attempts[-1]) if attempts else {}


def open_rework(record: State) -> ReworkEntry | None:
    """The rework round the current attempt was opened for, if any."""
    rounds = record.get("rework") or []
    return rounds[-1] if rounds and rounds[-1]["attempt"] == last_attempt(record).get("id") else None


def verified_count(record: State | None) -> int:
    acceptance = (record.get("acceptance") if record else None) or {}
    return sum(1 for ac in acceptance.values() if ac.get("status") == "verified")


def deferred_count(record: State | None) -> int:
    acceptance = (record.get("acceptance") if record else None) or {}
    return sum(1 for ac in acceptance.values() if ac.get("status") == "deferred")


def done_comment(verified: int, total: int, pr_number: int | None, merged: bool = False,
                 deferred: int = 0) -> str:
    text = f"{verified}/{total} AC verified"
    if deferred:
        text += f" · {deferred} in CI"
    if pr_number:
        text += f" · PR #{pr_number}"
    return f"{text} · merged" if merged else f"{text} · to merge"


def lead_fixes_ci(
    task_id: str,
    record: State | None,
    why_code: str,
    run_index: dict[tuple[str, str], list[runs.Run]],
    engine_fixes_ci: bool,
) -> bool:
    """Whether the task's lead is fixing CI (busy on `ci_failed` with `ci_fix` ready, or working on a CI rework)."""
    if why_code == "ci_failed":
        if not engine_fixes_ci:
            return False
        lead = activity.lead_run(record, run_index.get(("task", task_id), []))
        return lead is not None and runs.liveness(lead) == "alive" and not runs.is_idle(lead)
    if why_code == "changes_requested":
        rework = (record.get("rework") if record else None) or []
        return bool(rework and rework[-1].get("source") == "ci")
    return False


def card_detail(record: State, pending: bool = False) -> str | None:
    """The card comment for the task's state."""
    state = record["state"]
    if state == "in_progress":
        checkpoint = record.get("last_checkpoint")
        asked = open_rework(record)
        if asked and ((checkpoint.get("at") if checkpoint else None) or "") <= (
                last_attempt(record).get("started_at") or ""):
            return "changes requested: " + str(asked["feedback"])[:80]
        return (checkpoint.get("next") if checkpoint else None) or "lead agent working"
    if state == "in_review":
        return "review pending" if pending else "review passed: finish"
    if state == "blocked":
        if record["blocked_reason"] == task_states.USAGE_LIMIT:
            return limit_text.describe(record.get("limit"), labels=names.NAMES)
        return str(record["blocked_reason"])
    if state in ("to_merge", "done"):
        pr = record.get("pull_request")
        total = len(record.get("acceptance") or {})
        return done_comment(verified_count(record), total, pr.get("number") if pr else None,
                            merged=state == "done", deferred=deferred_count(record))
    return None


def card(task: dict[str, Any], record: State, ctx: Context) -> list[str]:
    workspace = task_context.workspace_path(record)
    pending = record["state"] == "in_review" and any(
        status != "passed" for status in review_status.gates(task, record, task_context.task_config(ctx), ctx).values())
    return hosts.update_card(workspace, task["id"], task["title"], record["state"] or "", card_detail(record, pending))
