"""Usage limits: a task whose agents stopped at one is blocked until the person resumes it.

Detection reads the end of the agents' own transcripts (internal formats of Claude Code and Codex,
so every field is read defensively and a file that cannot be read is ignored). Nothing here ever
resumes on its own.

Raises FactoryError `agent_limited` (EXIT_PRECONDITION): a review while the provider is still at
its limit. Resuming the task is in `task_resume`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo

from swfactory.adapters import agents as agent_providers
from swfactory.adapters import transcripts
from swfactory.adapters.agents.base import content_text
from swfactory.adapters.names import NAMES
from swfactory.app import activity, task_context
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.core import clock
from swfactory.core.output import EXIT_PRECONDITION, FactoryError, report_error
from swfactory.domain import limit_text, task_states
from swfactory.domain.records import Limit
from swfactory.store.state import State, iso

if TYPE_CHECKING:
    from swfactory.app.task_context import Context
    from swfactory.store.runs import Run

HEAD_BYTES = 512 * 1024  # where a reviewer's session names its review (its first prompt holds the whole design)
WINDOWS = ("session", "weekly")
DURATION_RESET = re.compile(
    r"resets\s+in\s+(?:(?P<hours>\d+)h)?(?:(?P<minutes>\d+)m)?(?:(?P<seconds>\d+)s)?", re.IGNORECASE)
ISO_RESET = re.compile(r"resets\s+at\s+(\S+)", re.IGNORECASE)
RESET = re.compile(
    r"resets\s+(?:(?P<month>[A-Za-z]{3})\s+(?P<day>\d{1,2}),?\s+(?:at\s+)?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>[ap]m)?(?:\s*\((?P<zone>[^)]+)\))?", re.IGNORECASE)
WAIT_NEXT = "wait for the reset and resume, do not cancel it (the person runs swfactory task resume {task})"


# --- Times ----------------------------------------------------------------------------------------


def zone(name: str | None) -> tzinfo | None:
    """The named time zone, or None (the machine's local time) when it is unknown here."""
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - no zone database (Windows) or not a zone name
        return None


def reset_from_text(text: str, seen: datetime) -> datetime | None:
    """The reset the limit message announces: "resets 9:40pm (Europe/Madrid)", "Resets in 143h57m55s",
    or for the weekly window, "resets Nov 23, 9am". The next such time after `seen`; None when unreadable."""
    if duration := DURATION_RESET.search(text):
        if any(duration.group(k) is not None for k in ("hours", "minutes", "seconds")):
            return seen + timedelta(hours=int(duration.group("hours") or 0),
                                    minutes=int(duration.group("minutes") or 0),
                                    seconds=int(duration.group("seconds") or 0))
    if iso_match := ISO_RESET.search(text):
        if parsed := clock.parse_time(iso_match.group(1).rstrip(".")):
            return parsed
    match = RESET.search(text)
    if not match or not (match["half"] or match["minute"]):
        return None
    hour, minute = int(match["hour"]), int(match["minute"] or 0)
    if match["half"]:
        hour = hour % 12 + (12 if match["half"].lower() == "pm" else 0)
    named = zone(match["zone"])
    local = seen.astimezone(named)
    try:
        wall = local.replace(tzinfo=None, hour=hour, minute=minute, second=0, microsecond=0)
        if match["month"]:
            wall = wall.replace(month=limit_text.MONTHS.index(match["month"].lower()) + 1, day=int(match["day"]))
        found = wall.replace(tzinfo=named) if named else wall.astimezone()
        if found <= seen:
            wall = wall.replace(year=wall.year + 1) if match["month"] else wall + timedelta(days=1)
            found = wall.replace(tzinfo=named) if named else wall.astimezone()
    except ValueError:
        return None
    return found


# --- Transcripts ----------------------------------------------------------------------------------


def _lines(path: Path, size: int, tail: bool) -> list[dict[str, Any]]:
    """The JSON objects in the last (or first) `size` bytes; a line cut in half is dropped."""
    try:
        return transcripts.read_jsonl(path, size, tail)[0]
    except OSError:
        return []


def _prompts(entry: dict[str, Any]) -> str:
    """What this entry says the user told the agent (tool results are not that)."""
    for holder in (entry.get("message"), entry.get("payload")):
        if isinstance(holder, dict) and holder.get("role") == "user":
            return content_text(holder.get("content"))
    return ""


_heads: dict[tuple[Path, int, tuple[str, ...]], str | None] = {}


def _review_of(path: Path, runs: list[str]) -> str | None:
    """The review a session was launched for, named in its first `HEAD_BYTES`. Those never change
    once the file is longer, so a long transcript is read once per set of runs."""
    try:
        key = (path, min(path.stat().st_size, HEAD_BYTES), tuple(runs))
    except OSError:
        return None
    if key not in _heads:
        if len(_heads) > 512:  # one entry per transcript and set of runs: forget them all now and then
            _heads.clear()
        head = "\n".join(_prompts(e) for e in _lines(path, HEAD_BYTES, tail=False))
        _heads[key] = next((run for run in runs if f"--review {run}" in head), None)
    return _heads[key]


def scan(record: State, ctx: Context, home: Path,
         run_index: dict[tuple[str, str], list[Run]] | None = None) -> list[dict[str, Any]]:
    """The agent sessions of the task's workspace in the current attempt: when each last did
    something, the limit message it stopped at (if that was the last thing) and, for a reviewer,
    the review it was launched for."""
    workspace = task_context.workspace_path(record)
    started = clock.parse_time(record["attempts"][-1].get("started_at")) if record["attempts"] else None
    since = started.timestamp() if started else 0.0
    accounts = ctx.accounts()
    runs = [r["id"] for r in record.get("review_runs", [])]
    review_of = (lambda path: _review_of(path, runs)) if runs else None
    attempt = record["attempts"][-1]["id"] if record.get("attempts") else None
    task_runs = activity.task_runs(record["task"], record, ctx.store.root, index=run_index)
    found: list[dict[str, Any]] = []
    for provider in agent_providers.PROVIDERS:
        found.extend(provider.limit_sessions(
            home, workspace, accounts, since,
            task_runs=task_runs, attempt=attempt, review_of=review_of,
        ))
    return found


def evaluate(record: State, ctx: Context, sessions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """`{provider, window, resets_at, seen_at, sessions}` when an agent of the task is stopped at a
    limit, else None. Counts the lead (the newest session that is not a review) and the reviewer of
    every unfinished review; a limit the task already came back from is not counted again."""
    unfinished = {r["id"] for r in record.get("review_runs", []) if r["status"] in task_states.UNFINISHED_RUNS}
    newest: dict[str | None, dict[str, Any]] = {}
    for session in sorted(sessions, key=lambda s: s["at"]):
        if session["review_id"] is None or session["review_id"] in unfinished:
            newest[session["review_id"]] = session
    acknowledged = clock.parse_time(record.get("limit_ack"))
    limited = [s for s in newest.values()
               if s["limit"] is not None and (acknowledged is None or s["at"] > acknowledged)]
    if not limited:
        return None
    details = [{"id": s["id"], "provider": s["provider"], "review_id": s["review_id"], **_window(s, ctx)}
               for s in limited]
    # The lead's limit is the task's; otherwise the reviewer's that resets last.
    primary = next((d for d in details if d["review_id"] is None),
                   max(details, key=lambda d: d["resets_at"] or ""))
    return {"provider": primary["provider"], "window": primary["window"], "resets_at": primary["resets_at"],
            "seen_at": max(s["at"] for s in limited).isoformat(), "sessions": details}


def _window(session: dict[str, Any], ctx: Context) -> dict[str, Any]:
    window = "weekly" if "weekly" in session["limit"].lower() else "session"
    usage = (ctx.accounts().get(session["provider"]) or {}).get(window) or {}
    reported = clock.parse_time(usage.get("resets_at"))
    if reported is None or reported <= session["at"]:
        reported = reset_from_text(session["limit"], session["at"])
    adapter = agent_providers.find(session["provider"])
    if adapter is not None:
        window = adapter.limit_window(session["limit"], session["at"], reported) or window
    return {"window": window, "resets_at": iso(reported.timestamp()) if reported else None}


def active_account(accounts: dict[str, Any], provider: str) -> str | None:
    listed = (accounts.get(provider) or {}).get("accounts", [])
    return next((a["id"] for a in listed if a.get("active")), None)


# --- Blocking -------------------------------------------------------------------------------------


def refresh(task_id: str, ctx: Context, home: Path | None = None,
            run_index: dict[tuple[str, str], list[Run]] | None = None) -> State | None:
    """Block the task whose agents stopped at a limit, or unblock it when they are working again
    (the person typed in a terminal). Whoever looks first applies it; it never fails the caller."""
    return _refresh(task_id, ctx, home, run_index=run_index)[0]


def _refresh(task_id: str, ctx: Context, home: Path | None = None,
             run_index: dict[tuple[str, str], list[Run]] | None = None) -> tuple[State | None, dict[str, Any] | None]:
    """`refresh`, and the limit it found (None when no agent is stopped)."""
    record = ctx.store.read_task(task_id)
    try:
        return _apply(task_id, record, ctx, home or Path.home(), run_index=run_index)
    except Exception as exc:  # noqa: BLE001 - looking at a task must work whatever the transcripts hold
        report_error("limits.refresh", f"{type(exc).__name__}: {exc}", task=task_id)
        return record, None


def _apply(task_id: str, record: State | None, ctx: Context, home: Path,
           run_index: dict[tuple[str, str], list[Run]] | None = None) -> tuple[State | None, dict[str, Any] | None]:
    if record is None or not record.get("workspace") or not (
            record["state"] in task_states.WORKING or task_states.limited(record)):
        return record, None
    sessions = scan(record, ctx, home, run_index=run_index)
    found = evaluate(record, ctx, sessions)
    blocked = task_states.limited(record)
    limit = record.get("limit")
    seen = clock.parse_time(limit.get("seen_at") if limit else None)
    if found:
        latest = clock.parse_time(found["seen_at"])
        if blocked and seen and latest and latest <= seen:
            return record, found
    elif not (blocked and seen and any(s["at"] > seen for s in sessions)):
        return record, found
    task = task_catalog.catalog(ctx, sync=False).get(task_id)
    if task is None or (not found and not task["approved"]):
        return record, found
    attempt = record["attempts"][-1]["id"]

    def apply(state: State) -> State:
        if state["attempts"][-1]["id"] != attempt or state.get("limit_ack") != record.get("limit_ack"):
            return state  # something else changed the task meanwhile
        if not found:
            return task_states.transition(state, "unblock") if task_states.limited(state) else state
        if state["state"] in task_states.WORKING:
            account = active_account(ctx.accounts(), found["provider"])
            state = task_states.transition(state, "block", reason=task_states.USAGE_LIMIT)
        elif task_states.limited(state):  # the account the limit was first seen on stays
            cur_limit = state.get("limit")
            account = cur_limit.get("account") if cur_limit else None
        else:
            return state
        state["limit"] = cast(Limit, {**{k: found[k] for k in ("provider", "window", "resets_at", "seen_at")},
                                      "account": account})
        return state

    updated = ctx.store.update_task(task_id, apply, task_states.USAGE_LIMIT if found else "usage_limit_over")
    task_cards.card(task, updated, ctx)
    return updated, found


# --- What can be done now -------------------------------------------------------------------------


def _passed(limit: Mapping[str, Any]) -> bool:
    resets = clock.parse_time(limit.get("resets_at"))
    return resets is not None and resets <= datetime.now(UTC)


def used_percent(accounts: dict[str, Any], provider: str) -> tuple[float, str | None] | None:
    """The fullest window of the provider's active account and when it resets; None when unknown."""
    usage = accounts.get(provider) or {}
    windows = [usage[w] for w in WINDOWS if usage.get(w)]
    if not windows:
        return None
    current = [(0.0 if _passed(w) else float(w["used_percent"]), w.get("resets_at")) for w in windows]
    return max(current, key=lambda c: (c[0], c[1] or ""))


def _below(accounts: dict[str, Any], provider: str) -> bool:
    used = used_percent(accounts, provider)
    return used is not None and used[0] < 100


def can_resume(record: State, accounts: dict[str, Any]) -> bool:
    """The same session can go on: its reset passed, or Orca reports its account below 100 %. A
    running session keeps the account it started with, so another active account does not count."""
    limit: Mapping[str, Any] = record.get("limit") or {}
    provider = str(limit.get("provider"))
    same_account = active_account(accounts, provider) == limit.get("account")
    return task_states.limited(record) and (_passed(limit) or (same_account and _below(accounts, provider)))


def can_relaunch(record: State, accounts: dict[str, Any]) -> bool:
    if not task_states.limited(record):
        return False
    limit: Mapping[str, Any] = record.get("limit") or {}
    provider = str(record["attempts"][-1].get("agent") or limit.get("provider"))
    switched = provider == limit.get("provider") and active_account(accounts, provider) != limit.get("account")
    return _passed(limit) or (switched and _below(accounts, provider))


def check_reviewer(provider: str, ctx: Context) -> None:
    """Refuse to launch a reviewer that would stop at once."""
    used = used_percent(ctx.accounts(), provider)
    if used is None or used[0] < 100:
        return
    until = limit_text.format_reset_time(used[1])
    raise FactoryError("agent_limited",
                       f"{NAMES.get(provider, provider)} is at its usage limit"
                       + (f" until {until}" if until else "")
                       + ": wait for the reset, or review with another agent", EXIT_PRECONDITION,
                       next="run the review again with --agent <another agent>")


def review_limited(task_id: str, run_id: str, ctx: Context) -> dict[str, Any] | None:
    """`{provider, resets_at}` when the reviewer of this run is stopped at a limit; blocks the task."""
    record, found = _refresh(task_id, ctx)
    if record is None or not record.get("workspace"):
        return None
    session = next((s for s in (found or {}).get("sessions", []) if s["review_id"] == run_id), None)
    return {"provider": session["provider"], "resets_at": session["resets_at"]} if session else None
