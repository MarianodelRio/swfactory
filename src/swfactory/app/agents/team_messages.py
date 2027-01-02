"""Shared Team messaging policy and guarded reply/note delivery."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from swfactory.app import activity
from swfactory.app.agents import replies, run_control
from swfactory.app.task import catalog
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_CONFLICT, EXIT_PRECONDITION, FactoryError, redact_secrets
from swfactory.domain import task_states
from swfactory.store import runs
from swfactory.store.state import State

_FAILED_END_REASONS = ("stopped", "launch_failed", "setup_failed")


def _current_lead(record: State | None, task_runs: list[runs.Run]) -> runs.Run | None:
    """Return the current lead run for `record`'s latest attempt, following same-session successors."""
    if not record or not record.get("attempts"):
        return None
    attempt_id = record["attempts"][-1].get("id")
    current = activity.lead_run(record, task_runs)
    if current is None or current.get("attempt") != attempt_id:
        return None
    try:
        start_idx = next(i for i, r in enumerate(task_runs) if r["id"] == current["id"])
    except StopIteration:
        return current
    for candidate in task_runs[start_idx + 1:]:
        sid = current.get("session_id")
        if (
            candidate["role"] == "lead"
            and candidate.get("attempt") == attempt_id
            and sid
            and (candidate.get("resume_session") == sid or candidate.get("session_id") == sid)
        ):
            current = candidate
    return current


def _waiting_for_review(record: State | None, attempt_id: int | None) -> bool:
    if not record or record.get("state") not in ("in_review", "to_merge"):
        return False
    review_runs = record.get("review_runs") or []
    return any(
        rr.get("attempt") == attempt_id and rr.get("status") in task_states.UNFINISHED_RUNS
        for rr in review_runs
    )


def _quiet_exit(run: runs.Run) -> bool:
    """Whether a finished run exited quietly and successfully with recorded Stop evidence."""
    if run.get("end_reason") in _FAILED_END_REASONS:
        return False
    if run.get("exit_code") not in (None, 0):
        return False
    state = run.get("agent_state")
    if state in ("asking", "idle"):
        return True
    return state == "ended" and str(run.get("last_event") or "").lower() == "stop"


def _reply_eligible(run: runs.Run, *, alive: bool) -> bool:
    if run.get("role") not in run_control.REPLY_ROLES or not run.get("session_id"):
        return False
    if run_control.reply_refusal(run, None, alive=alive) is not None:
        return False
    return True if alive else _quiet_exit(run)


def _subject_task(ctx: Context, run: runs.Run, task_record: State | None) -> State | None:
    if task_record is not None:
        return task_record
    subject = run["subject"]
    if subject.get("kind") == "task" and subject.get("id"):
        return ctx.store.read_task(str(subject["id"]))
    return None


def _is_current_recipient(
    ctx: Context, run: runs.Run, run_index: Mapping[tuple[str, str], list[runs.Run]], task_record: State | None,
) -> bool:
    role = run.get("role")
    subject = run["subject"]
    key = (str(subject.get("kind") or ""), str(subject.get("id") or ""))
    if role == "lead":
        if key[0] != "task":
            return False
        record = _subject_task(ctx, run, task_record)
        current = _current_lead(record, list(run_index.get(key, ())))
        if current is None or current["id"] != run["id"]:
            return False
        attempt_id = record["attempts"][-1].get("id") if record and record.get("attempts") else None
        if _waiting_for_review(record, attempt_id) and activity.run_state(run) in ("idle", "asking", "ended"):
            return False
        return True
    if role == "designer":
        designers = [r for r in run_index.get(key, ()) if r["role"] == "designer"]
        return bool(designers and designers[-1]["id"] == run["id"])
    return False


def capability(
    ctx: Context,
    run: runs.Run,
    run_index: Mapping[tuple[str, str], list[runs.Run]],
    task_record: State | None = None,
) -> tuple[str | None, str | None]:
    """Return `(message_mode, expect)` for `run` (`reply` | `note` | None)."""
    if not _is_current_recipient(ctx, run, run_index, task_record):
        return None, None
    liveness = runs.liveness(run)
    if liveness == "alive":
        if run.get("role") == "lead" and activity.run_state(run) == "working":
            record = _subject_task(ctx, run, task_record)
            if record is not None and record.get("state") in task_states.WORKING:
                return "note", run_control.run_stamp(run)
        if _reply_eligible(run, alive=True):
            return "reply", run_control.run_stamp(run)
        return None, None
    if liveness == "finished" and _reply_eligible(run, alive=False):
        return "reply", run_control.run_stamp(run)
    return None, None


def _reply_refusal_code(
    ctx: Context,
    run: runs.Run,
    run_index: Mapping[tuple[str, str], list[runs.Run]],
    task_record: State | None,
    expect: str | None,
) -> str | None:
    if run.get("role") not in run_control.REPLY_ROLES:
        return "role_not_replyable"
    if expect is not None and run_control.is_board_stamp(expect) and run_control.run_stamp(run) != expect:
        return "reply_stale"
    if not _is_current_recipient(ctx, run, run_index, task_record):
        return "reply_stale"
    liveness = runs.liveness(run)
    if liveness == "unknown":
        return "agent_busy" if run.get("status") in ("starting", "running") else "needs_terminal"
    alive = liveness == "alive"
    refusal = run_control.reply_refusal(run, expect, alive=alive)
    if refusal is not None:
        return refusal
    if not run.get("session_id"):
        return "session_unknown"
    if not alive and not _quiet_exit(run):
        return "needs_terminal"
    return None


def send_reply(ctx: Context, run_id: str, expect: str, text: str) -> dict[str, Any]:
    """Validate and deliver a board reply to `run_id`, returning the Team action receipt DTO."""
    root = ctx.store.root

    def verify(current: runs.Run) -> None:
        idx = runs.by_subject(root)
        code = _reply_refusal_code(ctx, current, idx, None, expect)
        if code is not None:
            raise run_control.reply_error(current["id"], code)

    result = replies.send(root, lambda: ctx, run_id, text, kind="answer", by="board", expect=expect, verify=verify)
    if result.get("mode") == "restarted":
        return {"run": run_id, "receipt": "session_resumed", "new_run": None, "command": None}
    new_run = str(result.get("new_run") or "")
    if result.get("opener") == "manual":
        command = redact_secrets(str(result.get("command") or ""))
        return {"run": run_id, "receipt": "run_manually", "new_run": new_run or None, "command": command}
    return {"run": run_id, "receipt": "starting_in_new_terminal", "new_run": new_run or None, "command": None}


def send_note(ctx: Context, run_id: str, expect: str, text: str) -> dict[str, Any]:
    """Validate and queue an ordinary task note for a live working lead, returning the Team action receipt DTO."""
    root = ctx.store.root
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION)
    if run.get("role") != "lead" or run["subject"].get("kind") != "task" or not run["subject"].get("id"):
        raise FactoryError("note_unavailable", "Notes are only available for a working task lead.", EXIT_CONFLICT)
    task_id = str(run["subject"]["id"])

    def guard(state: State) -> None:
        if state.get("state") not in task_states.WORKING:
            raise FactoryError("note_unavailable", "The task is not currently working.", EXIT_CONFLICT)
        fresh = runs.read(root, run_id)
        if fresh is None:
            raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION)
        if run_control.run_stamp(fresh) != expect:
            raise FactoryError("reply_stale", "The run changed. Refresh Team before trying again.", EXIT_CONFLICT)
        idx = runs.by_subject(root)
        current = _current_lead(state, list(idx.get(("task", task_id), ())))
        if current is None or current["id"] != fresh["id"]:
            raise FactoryError("reply_stale", "The run changed. Refresh Team before trying again.", EXIT_CONFLICT)
        if runs.liveness(fresh) != "alive" or activity.run_state(fresh) != "working":
            raise FactoryError("note_unavailable", "Notes are only available while the lead is working.", EXIT_CONFLICT)

    catalog.note(task_id, text, pause=False, ctx=ctx, guard=guard)
    return {"run": run_id, "receipt": "queued_for_checkpoint", "new_run": None, "command": None}
