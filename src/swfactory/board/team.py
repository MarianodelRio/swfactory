"""Team roster, KPIs, and selected-run detail projections."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from typing import Any

from swfactory.app import activity
from swfactory.app.review import status as review_status
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task_context import Context
from swfactory.board import team_kpis
from swfactory.core import clock
from swfactory.core.output import EXIT_PRECONDITION, FactoryError, redact_secrets
from swfactory.store import runs
from swfactory.store.state import State

CapabilityFn = Callable[
    [Context, runs.Run, Mapping[tuple[str, str], list[runs.Run]], State | None],
    tuple[str | None, str | None],
]

TEAM_ROLES = frozenset({"lead", "designer", "reviewer", "analyst", "director"})
ATTENTION_CODES = frozenset({
    "asking",
    "waiting",
    "limited",
    "error",
    "unstarted",
    "launch_failed",
    "setup_failed",
})
RUNNING_NOW_STATES = frozenset({
    "starting",
    "working",
    "asking",
    "waiting",
    "waiting_review",
    "idle",
})
TITLE_LIMIT = 300
EXCERPT_LIMIT = 300
REPLY_LIMIT = 20
REPLY_EXCERPT_LIMIT = 120
NOTE_LIMIT = 4000


def _short_text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return runs.short(value, limit)


def _utc_stamp(raw: Any) -> tuple[str | None, datetime | None]:
    parsed = clock.parse_time(raw)
    if parsed is None:
        return None, None
    utc_dt = parsed.astimezone(UTC)
    return utc_dt.strftime(clock.STAMP), utc_dt


def _run_state(run: runs.Run, liveness: str, waiting_review_tasks: Collection[str]) -> str:
    state = activity.run_state(run)
    role = str(run.get("role") or "")
    if role == "director" and liveness == "finished":
        if state in ("stopped", "launch_failed", "setup_failed"):
            return state
        agent_state = run.get("agent_state")
        if agent_state in ("limited", "error"):
            return str(agent_state)
        if run.get("error"):
            return "error"
        return "idle"
    subject = run.get("subject") or {}
    if role == "lead" and subject.get("kind") == "task" and str(subject.get("id") or "") in waiting_review_tasks:
        return activity.waiting_review_state("lead", state)
    return state


def _attention(run: runs.Run, state: str) -> tuple[dict[str, Any] | None, datetime | None]:
    if state not in ATTENTION_CODES:
        return None, None
    if state in ("asking", "waiting", "limited", "error"):
        raw_since = run.get("last_event_at")
    elif state == "unstarted":
        raw_since = run.get("opened_at") or run.get("created_at")
    else:
        raw_since = run.get("ended_at")
    since_str, parsed = _utc_stamp(raw_since)
    return {"code": state, "since": since_str}, parsed


def _terminal_mode(run: runs.Run, liveness: str) -> str:
    if str(run.get("role") or "") == "director":
        return "none"
    terminal = run.get("terminal")
    if not isinstance(terminal, dict):
        return "none"
    if terminal.get("opener") == "manual":
        return "manual"
    if liveness != "finished" and terminal.get("ref"):
        return "focus"
    return "none"


def _project_run(
    run: runs.Run,
    *,
    liveness: str,
    state: str,
    attention: dict[str, Any] | None,
    message_mode: str | None,
) -> dict[str, Any]:
    subject = run.get("subject") or {}
    model = run.get("model")
    title = _short_text(run.get("title"), TITLE_LIMIT) or ""
    return {
        "id": str(run["id"]),
        "role": str(run["role"]),
        "provider": str(run["provider"]),
        "model": redact_secrets(str(model)) if model is not None else None,
        "title": title,
        "subject": {
            "kind": str(subject.get("kind") or ""),
            "id": str(subject.get("id") or ""),
        },
        "liveness": liveness,
        "state": state,
        "attention": attention,
        "terminal": _terminal_mode(run, liveness),
        "message_mode": message_mode,
    }


def _suppressed_predecessors(ordered_runs: list[tuple[runs.Run, str]]) -> set[str]:
    """Finished runs that already have a newer run for the same session."""
    suppressed: set[str] = set()
    for idx, (run, liveness) in enumerate(ordered_runs):
        if liveness != "finished":
            continue
        session_key = run.get("session_id") or run.get("resume_session")
        if not session_key:
            continue
        subject = run.get("subject") or {}
        key = (run.get("role"), subject.get("kind"), subject.get("id"))
        for later, _later_live in ordered_runs[idx + 1:]:
            later_subject = later.get("subject") or {}
            later_key = (later.get("role"), later_subject.get("kind"), later_subject.get("id"))
            if later_key == key and (
                later.get("resume_session") == session_key or later.get("session_id") == session_key
            ):
                suppressed.add(str(run["id"]))
                break
    return suppressed


def _row_sort_key(item: tuple[dict[str, Any], datetime | None]) -> tuple[Any, ...]:
    row, parsed_since = item
    if row["attention"] is not None:
        return (
            0,
            0 if parsed_since is not None else 1,
            parsed_since.timestamp() if parsed_since is not None else 0.0,
            row["id"],
        )
    return (1, row["role"], row["title"].casefold(), row["id"])


def board_payload(
    ctx: Context,
    run_index: Mapping[tuple[str, str], list[runs.Run]],
    *,
    records: Mapping[str, State | None] | None = None,
    waiting_review_tasks: Collection[str] = (),
    capability: CapabilityFn | None = None,
) -> dict[str, Any]:
    """Build the `team` subobject for `/api/board` from the already-loaded run index."""
    all_runs = sorted(
        (run for group in run_index.values() for run in group if run.get("role") in TEAM_ROLES),
        key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")),
    )
    ordered_with_live = [(run, runs.liveness(run)) for run in all_runs]
    suppressed = _suppressed_predecessors(ordered_with_live)

    latest_by_role_subject: dict[tuple[str, str, str], str] = {}
    for run, _live in ordered_with_live:
        subject = run.get("subject") or {}
        key = (str(run["role"]), str(subject.get("kind") or ""), str(subject.get("id") or ""))
        latest_by_role_subject[key] = str(run["id"])

    running_ids: set[str] = set()
    projected: list[tuple[dict[str, Any], datetime | None]] = []
    for run, liveness in ordered_with_live:
        state = _run_state(run, liveness, waiting_review_tasks)
        if liveness == "alive" and state in RUNNING_NOW_STATES:
            running_ids.add(str(run["id"]))
        if str(run["id"]) in suppressed:
            continue

        subject = run.get("subject") or {}
        subject_kind = str(subject.get("kind") or "")
        subject_id = str(subject.get("id") or "")
        role = str(run["role"])
        attention, parsed_since = _attention(run, state)

        task_record = records.get(subject_id) if records is not None and subject_kind == "task" else None
        message_mode, _expect = capability(ctx, run, run_index, task_record) if capability is not None else (None, None)

        is_latest = latest_by_role_subject.get((role, subject_kind, subject_id)) == str(run["id"])
        include = (
            liveness in ("alive", "unknown")
            or (is_latest and (role == "director" or attention is not None or message_mode is not None))
        )
        if not include:
            continue

        row = _project_run(
            run,
            liveness=liveness,
            state=state,
            attention=attention,
            message_mode=message_mode,
        )
        projected.append((row, parsed_since))

    projected.sort(key=_row_sort_key)
    return {
        "runs": [row for row, _parsed in projected],
        "kpis": {
            "prs_merged_7d": team_kpis.prs_merged_7d(ctx.store.root),
            "agents_running_now": len(running_ids),
        },
    }


def _detail_waiting_review_tasks(
    ctx: Context,
    run: runs.Run,
    state: str,
    task_record: State | None,
) -> set[str]:
    subject = run.get("subject") or {}
    subject_id = str(subject.get("id") or "")
    if (
        run.get("role") != "lead"
        or subject.get("kind") != "task"
        or task_record is None
        or task_record.get("state") not in ("in_review", "to_merge")
        or state not in ("idle", "asking")
    ):
        return set()
    try:
        task = task_catalog.catalog(ctx, sync=False).get(subject_id)
        if task is None:
            return set()
        statuses = review_status.gates(task, task_record, ctx.config(), ctx)
    except FactoryError:
        return set()
    return {subject_id} if statuses.get("review") in ("running", "pending") else set()


def _reply_excerpts(run: runs.Run) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for entry in (run.get("replies") or [])[-REPLY_LIMIT:]:
        if not isinstance(entry, dict):
            continue
        at_utc, _parsed = _utc_stamp(entry.get("at"))
        if at_utc is None:
            continue
        items.append({
            "at": at_utc,
            "text": runs.short(str(entry.get("excerpt") or ""), REPLY_EXCERPT_LIMIT),
        })
    return items


def _task_notes(run: runs.Run, task_record: State | None) -> list[dict[str, str]]:
    subject = run.get("subject") or {}
    if run.get("role") != "lead" or subject.get("kind") != "task" or task_record is None:
        return []
    items: list[dict[str, str]] = []
    for note in task_record.get("notes") or []:
        if not isinstance(note, dict) or note.get("pause"):
            continue
        at_utc, _parsed = _utc_stamp(note.get("at"))
        if at_utc is None:
            continue
        items.append({
            "at": at_utc,
            "text": runs.short(str(note.get("text") or ""), NOTE_LIMIT),
            "receipt": "handed_over" if note.get("read") else "queued_for_checkpoint",
        })
    return items


def run_detail(
    ctx: Context,
    run_id: str,
    *,
    capability: CapabilityFn | None = None,
) -> dict[str, Any]:
    """Return the detail payload for one managed run, reading only the run and its subject state."""
    run = runs.read(ctx.store.root, run_id)
    if run is None:
        raise FactoryError("run_not_found", "Run not found.", EXIT_PRECONDITION)

    subject = run.get("subject") or {}
    subject_kind = str(subject.get("kind") or "")
    subject_id = str(subject.get("id") or "")
    task_record = ctx.store.read_task(subject_id) if subject_kind == "task" and subject_id else None
    run_index = (
        {(subject_kind, subject_id): runs.for_subject(ctx.store.root, subject_kind, subject_id)}
        if subject_kind and subject_id
        else {}
    )

    liveness = runs.liveness(run)
    raw_state = activity.run_state(run)
    waiting_review_tasks = _detail_waiting_review_tasks(ctx, run, raw_state, task_record)
    state = _run_state(run, liveness, waiting_review_tasks)
    attention, _parsed = _attention(run, state)

    message_mode, raw_expect = (
        capability(ctx, run, run_index, task_record) if capability is not None else (None, None)
    )
    expect = raw_expect if message_mode in ("reply", "note") else None

    return {
        "run": _project_run(
            run,
            liveness=liveness,
            state=state,
            attention=attention,
            message_mode=message_mode,
        ),
        "expect": expect,
        "question": _short_text(run.get("question"), EXCERPT_LIMIT) if state == "asking" else None,
        "latest_excerpt": _short_text(run.get("last_message"), EXCERPT_LIMIT),
        "reply_excerpts": _reply_excerpts(run),
        "task_notes": _task_notes(run, task_record),
    }
