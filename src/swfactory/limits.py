"""Usage limits: a task whose agents stopped at one is blocked until the person resumes it.

Detection reads the end of the agents' own transcripts (internal formats of Claude Code and Codex,
so every field is read defensively and a file that cannot be read is ignored). Nothing here ever
resumes on its own.

Raises FactoryError `agent_limited` (EXIT_PRECONDITION): a review while the provider is still at
its limit. Resuming the task is in `task_resume`.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from swfactory import activity, system, transcripts
from swfactory.names import NAMES as NAMES  # re-exported: tasks.py reads limits.NAMES
from swfactory.output import EXIT_PRECONDITION, FactoryError
from swfactory.state import State, iso

if TYPE_CHECKING:
    from swfactory.tasks import Context

REASON = "usage_limit"
TAIL_BYTES = 64 * 1024  # detection reads no more than this of each transcript
HEAD_BYTES = 512 * 1024  # where a reviewer's session names its review (its first prompt holds the whole design)
NEWEST = 12  # transcripts of one workspace read per provider
UNFINISHED_RUNS = ("reserved", "running", "launch_unknown")
WINDOWS = ("session", "weekly")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
CODEX_LIMIT = re.compile(r"You['’]ve hit your [^\n]{0,40}?limit\s*·\s*resets\b")
DURATION_RESET = re.compile(
    r"resets\s+in\s+(?:(?P<hours>\d+)h)?(?:(?P<minutes>\d+)m)?(?:(?P<seconds>\d+)s)?", re.IGNORECASE)
ISO_RESET = re.compile(r"resets\s+at\s+(\S+)", re.IGNORECASE)
RESET = re.compile(
    r"resets\s+(?:(?P<month>[A-Za-z]{3})\s+(?P<day>\d{1,2}),?\s+(?:at\s+)?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>[ap]m)?(?:\s*\((?P<zone>[^)]+)\))?", re.IGNORECASE)
WAIT_NEXT = "wait for the reset and resume, do not cancel it (the person runs swfactory task resume {task})"


# --- Times ----------------------------------------------------------------------------------------


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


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
        if parsed := parse_time(iso_match.group(1).rstrip(".")):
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
            wall = wall.replace(month=MONTHS.index(match["month"].lower()) + 1, day=int(match["day"]))
        found = wall.replace(tzinfo=named) if named else wall.astimezone()
        if found <= seen:
            wall = wall.replace(year=wall.year + 1) if match["month"] else wall + timedelta(days=1)
            found = wall.replace(tzinfo=named) if named else wall.astimezone()
    except ValueError:
        return None
    return found


def clock(value: str | None) -> str | None:
    """A reset time as the person reads it: "13:50", with the date when it is not today."""
    moment = parse_time(value)
    if moment is None:
        return None
    local = moment.astimezone()
    if local.date() == datetime.now().astimezone().date():
        return local.strftime("%H:%M")
    return f"{MONTHS[local.month - 1].capitalize()} {local.day} {local.strftime('%H:%M')}"


def describe(limit: dict[str, Any] | None) -> str:
    limit = limit or {}
    name = NAMES.get(str(limit.get("provider")), "Usage")
    until = clock(limit.get("resets_at"))
    return f"⏸ {name} limit until {until}" if until else f"⏸ {name} limit (reset time unknown)"


# --- Transcripts ----------------------------------------------------------------------------------


CLAUDE_INTERNAL = ("<task-notification>", "<local-command", "<command-name>")


def _lines(path: Path, size: int, tail: bool) -> list[dict[str, Any]]:
    """The JSON objects in the last (or first) `size` bytes; a line cut in half is dropped."""
    try:
        return transcripts.read_jsonl(path, size, tail)[0]
    except OSError:
        return []


def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(str(b.get("text", "")) for b in content
                     if isinstance(b, dict) and b.get("type") in ("text", "input_text", "output_text"))


def _claude_entry(entry: dict[str, Any]) -> tuple[str, str] | None:
    """("limit"|"activity", text) for an entry that says what the session is doing, else None:
    metadata, and messages Claude Code writes by itself, change nothing."""
    kind = entry.get("type")
    message = entry.get("message")
    if kind not in ("user", "assistant") or not isinstance(message, dict) or entry.get("isMeta"):
        return None
    text = content_text(message.get("content"))
    if kind == "assistant":
        if entry.get("isApiErrorMessage"):
            return ("limit" if entry.get("error") == "rate_limit" else "activity"), text
        return None if message.get("model") == "<synthetic>" else ("activity", text)
    if text.startswith(CLAUDE_INTERNAL):
        return None
    return "activity", text


def _codex_entry(entry: dict[str, Any]) -> tuple[str, str] | None:
    payload = entry.get("payload")
    if not isinstance(payload, dict):
        return None
    kind, role = payload.get("type"), payload.get("role")
    if kind in ("function_call", "function_call_output", "custom_tool_call", "local_shell_call", "user_message"):
        return "activity", ""
    if kind in ("agent_message", "error", "stream_error"):
        text = str(payload.get("message", ""))
    elif kind == "message" and role in ("user", "assistant"):
        text = content_text(payload.get("content"))
        if role == "user":
            return "activity", text
    else:
        return None
    return ("limit" if CODEX_LIMIT.match(text.strip()) else "activity"), text


def _prompts(entry: dict[str, Any]) -> str:
    """What this entry says the user told the agent (tool results are not that)."""
    for holder in (entry.get("message"), entry.get("payload")):
        if isinstance(holder, dict) and holder.get("role") == "user":
            return content_text(holder.get("content"))
    return ""


def _recent(paths: list[Path], since: float) -> list[Path]:
    stamped = []
    for path in paths:
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if modified >= since:
            stamped.append((modified, path))
    return [path for _, path in sorted(stamped, reverse=True)]


def _codex_roots(home: Path, accounts: dict[str, Any]) -> list[Path]:
    homes = [Path(a["home"]) for a in (accounts.get("codex") or {}).get("accounts", []) if a.get("home")]
    return list(dict.fromkeys(base / "sessions" for base in [home / ".codex", *homes]))


def _codex_files(home: Path, workspace: Path, accounts: dict[str, Any], since: float) -> list[Path]:
    every = [p for root in _codex_roots(home, accounts) for p in activity.codex_rollouts(root)]
    found: list[Path] = []
    for path in _recent(every, since):
        meta = activity.codex_meta(path)
        if (meta is not None and system.same_path(meta.get("cwd"), workspace)
                and "subagent" not in json.dumps(meta.get("source", "")).lower()):
            found.append(path)
            if len(found) == NEWEST:
                break
    return found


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


def scan(record: State, ctx: Context, home: Path) -> list[dict[str, Any]]:
    """The agent sessions of the task's workspace in the current attempt: when each last did
    something, the limit message it stopped at (if that was the last thing) and, for a reviewer,
    the review it was launched for."""
    from swfactory import tasks

    workspace = tasks.workspace_path(record)
    started = parse_time(record["attempts"][-1].get("started_at")) if record["attempts"] else None
    since = started.timestamp() if started else 0.0
    accounts = ctx.accounts()
    claude = [p for folder in activity.claude_project_dirs(activity.claude_roots(home, accounts), workspace)
              for p in activity.listing(folder)[1] if p.name.endswith(".jsonl")]
    files = [("claude", p) for p in _recent(claude, since)[:NEWEST]]
    files += [("codex", p) for p in _codex_files(home, workspace, accounts, since)]
    runs = [r["id"] for r in record.get("review_runs", [])]
    found = []
    for provider, path in files:
        parse = _claude_entry if provider == "claude" else _codex_entry
        for entry in reversed(_lines(path, TAIL_BYTES, tail=True)):
            said, at = parse(entry), parse_time(entry.get("timestamp"))
            if said and at and at.timestamp() >= since:
                break
        else:
            continue
        found.append({"id": path.stem, "provider": provider, "at": at,
                      "limit": said[1] if said[0] == "limit" else None,
                      "review_id": _review_of(path, runs) if runs else None})
    attempt = record["attempts"][-1]["id"] if record.get("attempts") else None
    for run in activity.task_runs(record["task"], record, ctx.store.root):
        if run.get("provider") != "antigravity":
            continue
        if attempt is not None and run.get("attempt") is not None and run.get("attempt") != attempt:
            continue
        at = parse_time(run.get("last_event_at"))
        if at is None or at.timestamp() < since:
            continue
        limit_text = (run.get("last_message") or run.get("error") or "usage limit"
                      if run.get("agent_state") == "limited" else None)
        found.append({"id": run.get("session_id") or run["id"], "provider": "antigravity", "at": at,
                      "limit": limit_text, "review_id": run.get("review_id")})
    return found


def evaluate(record: State, ctx: Context, sessions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """`{provider, window, resets_at, seen_at, sessions}` when an agent of the task is stopped at a
    limit, else None. Counts the lead (the newest session that is not a review) and the reviewer of
    every unfinished review; a limit the task already came back from is not counted again."""
    unfinished = {r["id"] for r in record.get("review_runs", []) if r["status"] in UNFINISHED_RUNS}
    newest: dict[str | None, dict[str, Any]] = {}
    for session in sorted(sessions, key=lambda s: s["at"]):
        if session["review_id"] is None or session["review_id"] in unfinished:
            newest[session["review_id"]] = session
    acknowledged = parse_time(record.get("limit_ack"))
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
    reported = parse_time(usage.get("resets_at"))
    if reported is None or reported <= session["at"]:
        reported = reset_from_text(session["limit"], session["at"])
    # Antigravity's message does not say which window it is: only the weekly one resets that late.
    if session["provider"] == "antigravity" and reported and reported - session["at"] > timedelta(hours=5):
        window = "weekly"
    return {"window": window, "resets_at": iso(reported.timestamp()) if reported else None}


def active_account(accounts: dict[str, Any], provider: str) -> str | None:
    listed = (accounts.get(provider) or {}).get("accounts", [])
    return next((a["id"] for a in listed if a.get("active")), None)


# --- Blocking -------------------------------------------------------------------------------------


def limited(record: State | None) -> bool:
    return record is not None and record["state"] == "blocked" and record["blocked_reason"] == REASON


def refresh(task_id: str, ctx: Context, home: Path | None = None) -> State | None:
    """Block the task whose agents stopped at a limit, or unblock it when they are working again
    (the person typed in a terminal). Whoever looks first applies it; it never fails the caller."""
    return _refresh(task_id, ctx, home)[0]


def _refresh(task_id: str, ctx: Context, home: Path | None = None) -> tuple[State | None, dict[str, Any] | None]:
    """`refresh`, and the limit it found (None when no agent is stopped)."""
    record = ctx.store.read_task(task_id)
    try:
        return _apply(task_id, record, ctx, home or Path.home())
    except Exception:  # noqa: BLE001 - looking at a task must work whatever the transcripts hold
        return record, None


def _apply(task_id: str, record: State | None, ctx: Context,
           home: Path) -> tuple[State | None, dict[str, Any] | None]:
    from swfactory import tasks

    if record is None or not record.get("workspace") or not (record["state"] in tasks.WORKING or limited(record)):
        return record, None
    sessions = scan(record, ctx, home)
    found = evaluate(record, ctx, sessions)
    blocked = limited(record)
    seen = parse_time((record.get("limit") or {}).get("seen_at"))
    if found:
        latest = parse_time(found["seen_at"])
        if blocked and seen and latest and latest <= seen:
            return record, found
    elif not (blocked and seen and any(s["at"] > seen for s in sessions)):
        return record, found
    task = tasks.catalog(ctx, sync=False).get(task_id)
    if task is None or (not found and not task["approved"]):
        return record, found
    attempt = record["attempts"][-1]["id"]

    def apply(state: State) -> State:
        if state["attempts"][-1]["id"] != attempt or state.get("limit_ack") != record.get("limit_ack"):
            return state  # something else changed the task meanwhile
        if not found:
            return tasks.transition(state, "unblock") if limited(state) else state
        if state["state"] in tasks.WORKING:
            account = active_account(ctx.accounts(), found["provider"])
            state = tasks.transition(state, "block", reason=REASON)
        elif limited(state):  # the account the limit was first seen on stays
            account = (state.get("limit") or {}).get("account")
        else:
            return state
        state["limit"] = {**{k: found[k] for k in ("provider", "window", "resets_at", "seen_at")},
                          "account": account}
        return state

    updated = ctx.store.update_task(task_id, apply, REASON if found else "usage_limit_over")
    tasks._card(task, updated, ctx)
    return updated, found


# --- What can be done now -------------------------------------------------------------------------


def _passed(limit: dict[str, Any]) -> bool:
    resets = parse_time(limit.get("resets_at"))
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
    limit = record.get("limit") or {}
    provider = str(limit.get("provider"))
    same_account = active_account(accounts, provider) == limit.get("account")
    return limited(record) and (_passed(limit) or (same_account and _below(accounts, provider)))


def can_relaunch(record: State, accounts: dict[str, Any]) -> bool:
    if not limited(record):
        return False
    limit = record.get("limit") or {}
    provider = str(record["attempts"][-1].get("agent") or limit.get("provider"))
    switched = provider == limit.get("provider") and active_account(accounts, provider) != limit.get("account")
    return _passed(limit) or (switched and _below(accounts, provider))


def check_reviewer(provider: str, ctx: Context) -> None:
    """Refuse to launch a reviewer that would stop at once."""
    used = used_percent(ctx.accounts(), provider)
    if used is None or used[0] < 100:
        return
    until = clock(used[1])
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
