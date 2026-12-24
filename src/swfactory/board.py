"""`swfactory board`: a local board of the repository in two tabs. *Planning* shows the person's ideas
and every change (a feature) with its design and tasks; *Development* shows the tasks being built,
in To do, In progress, In review and Done. On its own the board records only facts it observes
(merges, deploys); the person's clicks approve a design, plan and start tasks, request changes on a
finished task, keep ideas and group changes, always through the same functions the CLI calls. A
small HTTP server (standard library only, 127.0.0.1) serves one page that polls `/api/board`; it
runs in the background and stops by itself when nobody looks at it."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
import re
import secrets
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from swfactory import (
    activity,
    antigravity,
    board_page,
    config,
    conversation,
    design,
    design_model,
    git,
    launcher,
    limit_text,
    limits,
    locks,
    orca,
    planning,
    quick_records,
    replies,
    runs,
    spawn,
    sync,
    system,
    task_resume,
    task_states,
    tasks,
    tokens,
    trust,
    verification,
)
from swfactory.output import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_PRECONDITION,
    EXIT_UNAVAILABLE,
    EXIT_USAGE,
    FactoryError,
    error_envelope,
    mask_secrets,
    ok_envelope,
)
from swfactory.state import TaskStore, iso, now
from swfactory.state import parse as parse_stamp

QUICK_OPEN_DAYS = 7
CACHE_SECONDS = 2.0  # a snapshot older than this is recomputed behind the next request
START_TIMEOUT = 10.0
IDLE_CHECK_SECONDS = 15.0
ROW_SECONDS = 60.0  # the longest a task's row is reused while nothing it is made of changes
CI_WORKERS = 3  # `gh` calls at once
MERGES_SECONDS = 60.0  # how often the server fetches origin and records merged tasks
USAGE_SECONDS = 60.0  # how often the server asks Orca / agy for the accounts' usage
USAGE_BACKOFF_SECONDS = 300.0  # back off to 5 minutes when agy is missing or fails
CI_SECONDS = 60.0  # how long a PR's CI answer is reused
MERGE_WAIT_SECONDS = 15.0  # how long GitHub's answer on a ready-to-merge task's PR is reused
INFO_FILE = "board.json"
LOCK_FILE = "board.lock"
TOKEN_HEADER = "X-Swfactory-Token"
# Set by `start` so it recognizes the server it launched (on Windows a venv's python.exe is a
# launcher, so the server's pid is not the pid `start` sees).
LAUNCH_VARIABLE = "SWFACTORY_BOARD_LAUNCH"
LOG_FILE = "board.log"
# The person's actions from the page (POST, JSON body, the page's action token in TOKEN_HEADER).
APPROVE_DESIGN = "/api/changes/approve"
REJECT_DESIGN = "/api/changes/reject"
SET_GROUP = "/api/changes/group"
REQUEST_CHANGES = "/api/changes/request-changes"
TODO_TASK = "/api/tasks/todo"
LAUNCH_TASK = "/api/tasks/launch"
REWORK_TASK = "/api/tasks/rework"
RESUME_TASK = "/api/tasks/resume"
APPROVE_CATEGORY = "/api/tasks/approve-category"
FOCUS_TERMINAL = "/api/terminal"
STOP_RUN = "/api/runs/stop"
OPEN_RUN = "/api/runs/open"
CHECK_MERGE = "/api/tasks/check-merge"
PUBLISH_TASK = "/api/tasks/publish"
ADD_IDEA = "/api/ideas/add"
EDIT_IDEA = "/api/ideas/edit"
DROP_IDEA = "/api/ideas/drop"
DESIGN_IDEA = "/api/ideas/design"
DISMISS_START = "/api/tasks/dismiss-start"
DISMISS_MERGE_WARNINGS = "/api/tasks/dismiss-merge-warnings"
REPLY_RUN = "/api/runs/reply"
UNBLOCK_TASK = "/api/tasks/unblock"
RECOVER_TASK = "/api/tasks/recover"
NOTE_TASK = "/api/tasks/note"
CLEANUP_TASK = "/api/tasks/cleanup"
ACTIONS = (APPROVE_DESIGN, REJECT_DESIGN, REQUEST_CHANGES, SET_GROUP, TODO_TASK, LAUNCH_TASK, REWORK_TASK,
           RESUME_TASK, APPROVE_CATEGORY,
           FOCUS_TERMINAL, STOP_RUN, OPEN_RUN, CHECK_MERGE, PUBLISH_TASK, ADD_IDEA, EDIT_IDEA, DROP_IDEA, DESIGN_IDEA,
           DISMISS_START, DISMISS_MERGE_WARNINGS, REPLY_RUN, UNBLOCK_TASK, RECOVER_TASK, NOTE_TASK, CLEANUP_TASK)
MAX_BODY = 16 * 1024
SUMMARY_CHARS = 280
TITLE_CHARS = 120


# --- What the page shows --------------------------------------------------------------------------


def _fetch_antigravity_usage() -> dict[str, Any] | None:
    raw = launcher.agent_usage("antigravity")
    if raw is None:
        return None
    windows = antigravity.usage_windows(raw)
    if not (windows.get("session") or windows.get("weekly")):
        return None
    return {**windows, "as_of": now()}


def _usage_entries(accounts: dict[str, Any], agy_usage: dict[str, Any] | None,
                   orca_at: str | None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for provider in config.AGENT_NAMES:
        found = accounts.get(provider) or {}
        if found.get("session") or found.get("weekly"):
            entry: dict[str, Any] = {
                "provider": provider,
                "session": found.get("session"),
                "weekly": found.get("weekly"),
                "source": "orca",
                "as_of": orca_at,
                "usage_status": "ok",
            }
            if isinstance(found.get("plan"), str) and found["plan"].strip():
                entry["plan"] = found["plan"].strip()
            entries.append(entry)
        elif provider == "antigravity" and agy_usage and (agy_usage.get("session") or agy_usage.get("weekly")):
            entries.append({
                "provider": provider,
                "session": agy_usage.get("session"),
                "weekly": agy_usage.get("weekly"),
                "source": "agy",
                "as_of": agy_usage.get("as_of"),
                "usage_status": "ok",
            })
        else:
            entries.append({
                "provider": provider,
                "session": None,
                "weekly": None,
                "source": None,
                "as_of": None,
                "usage_status": "not_available",
            })
    return entries


def collect(ctx: tasks.Context, home: Path, *, antigravity_usage: dict[str, Any] | None = None,
            fetch_antigravity: bool = True, orca_at: str | None = None) -> dict[str, Any]:
    """The whole board as JSON. It never marks a task interrupted (`/factory-status` does that); the
    one state it applies is a usage limit an agent stopped at. The server records merges separately."""
    cfg = config.load_config(ctx.main_checkout / ".factory" / "config.toml")
    categories = cfg["approvals"]["categories"]
    base = ctx.base()
    try:
        plan = planning.read(ctx.store.root)
    except FactoryError as exc:  # the board still shows the tasks; the page shows the problem
        plan = {"ideas": [], "groups": {}, "todo": [], "error": exc.message}
    todo = {t for t in plan.get("todo") or [] if isinstance(t, str)}
    accounts = ctx.accounts()
    orca_stamp = orca_at or now()
    agy_found = accounts.get("antigravity") or {}
    if not (agy_found.get("session") or agy_found.get("weekly")) and antigravity_usage is None and fetch_antigravity:
        antigravity_usage = _fetch_antigravity_usage()
    transcripts = activity.claude_roots(home, accounts)
    rows = []
    catalog = tasks.catalog(ctx, sync=False)
    stamps, records = {}, {}
    for task_id in catalog:  # the stamp first: a write meanwhile only recomputes the row next time
        stamps[task_id] = _stamp(ctx.store.root / f"{task_id}.json")
        records[task_id] = limits.refresh(task_id, ctx, home)
    _prune(ctx, catalog)
    _fetch_ci(ctx, records)
    shared = (_stamp(ctx.main_checkout / ".factory" / "config.toml"), base,
              git.ref_tips([f"refs/remotes/origin/{base}", f"refs/heads/{base}"], ctx.main_checkout)
              if base and any(records.values()) else "")
    heads = (git.worktree_heads(ctx.main_checkout)
             if any(r is not None and r["state"] in tasks.ACTIVE for r in records.values()) else {})
    run_index = runs.by_subject(ctx.store.root)
    places = locks.verify_places(ctx.store.root)
    for task in catalog.values():
        record = records[task["id"]]
        stamp = stamps[task["id"]]
        working = record is not None and record["state"] in task_states.WORKING
        active = record is not None and record["state"] in tasks.ACTIVE
        live = activity.liveness(record, ctx.store.root) if working and record else None
        missing = activity.workspace_missing(record) if active and record else False
        finished = record is not None and record["state"] == "to_merge"
        row = _row(task, record, live, missing, cfg, ctx, (stamp, *shared), heads)
        row["ci"] = _ci(ctx, task["id"], record) if finished and record else None
        row["code_scanning"] = _code_scanning(ctx, task["id"], record) if finished and record else None
        row["merge_wait"] = _merge_wait(ctx, task["id"], record)
        if place := places.get(task["id"]):  # set every time: it changes without the task changing
            row["verify_lock"] = place
        row["design_changed"] = active and not task["approved"]
        row["runs"] = (activity.runs(task["id"], record, home, ctx.store.root, roots=transcripts, index=run_index)
                       if record and record.get("workspace") else [])
        if (row["review_status"] or {}).get("review") in ("running", "pending") and row["state"] == "in_review":
            activity.wait_for_review(row["runs"])  # a lead that waits in the background for its review
        needing = activity.needing(row["runs"]) if active else None
        row["needs_you"] = needing is not None
        row["needs_text"] = activity.needs_words(needing) if needing else None
        row["todo"] = row["state"] in ("pending", "ready") and task["id"] in todo
        _mark_start(row, ctx.store.root)
        row["column"] = _column(row)
        row["can_resume"] = record is not None and limits.can_resume(record, accounts)
        row["can_relaunch"] = record is not None and limits.can_relaunch(record, accounts)
        row["can_cleanup"] = (record is not None and record["state"] == "done" and record.get("cleanup") != "done"
                              and bool(record.get("workspace")) and tasks.workspace_path(record).is_dir())
        row["can_continue"] = _can_continue(task, record, missing, run_index)
        row["sensitive"] = _sensitive(task["id"], record, cfg, ctx, (stamp, *shared), heads) if active else []
        row["approval_waiting"] = _approval_waiting(record)
        row["attention"] = _attention(row)
        row["lead_run"] = (tasks.last_attempt(record).get("run") or tasks.last_attempt(record).get("terminal")
                                if record and record["state"] in tasks.ACTIVE else None)
        row["updated_at"] = iso(stamp[0] / 1e9) if record and stamp else None
        row["merged_at"] = record.get("merged_at") if record else None
        row["merge_warnings"] = list((record or {}).get("merge_warnings") or [])
        row["category_approvals"] = [{k: entry.get(k) for k in ("category", "approved_at", "note")}
                                     for entry in (record or {}).get("category_approvals") or []]
        rows.append(row)
    rows.sort(key=_order)

    groups = {k: v for k, v in (plan.get("groups") or {}).items() if isinstance(v, str)}
    designers = plan.get("designers")
    designers = designers if isinstance(designers, dict) else {}
    changes = _changes(ctx, rows, groups, cfg, designers)
    for change in changes:  # a change that came from an idea: who designs it, while in design
        found = designers.get(change["id"])
        if change["phase"] == "in_design" and isinstance(found, dict) and found.get("agent") in config.AGENT_NAMES:
            change["designer"] = found["agent"]
        agent = activity.designer(run_index, found.get("idea")) if isinstance(found, dict) else None
        change["agent"] = _shown_agent(agent)
        change["revising"] = planning.revising(ctx.store.root, change["id"], designers) is not None
        change["attention"] = _change_attention(change, agent)
    ideas = [{**{k: idea.get(k) for k in ("id", "title", "text", "created_at", "state", "designing", "origin")},
              **_idea_agent(idea, run_index)} for idea in plan.get("ideas") or [] if isinstance(idea, dict)]
    return {
        "repo": ctx.main_checkout.name,
        "path": str(ctx.main_checkout),
        "base": ctx.base(),
        "generated_at": now(),
        "sources": {"claude": "ok" if any(root.is_dir() for root in transcripts) else "unavailable",
                    "codex": "ok" if (home / ".codex" / "sessions").is_dir() else "unavailable",
                    "antigravity": "ok" if (home / ".gemini" / "antigravity-cli").is_dir() else "unavailable"},
        "usage": _usage_entries(accounts, antigravity_usage, orca_stamp),
        "counts": {"planning": sum(1 for c in changes if c["attention"]) + sum(1 for i in ideas if i["attention"]),
                   "development": sum(1 for r in rows if r["attention"])},
        "ideas": ideas,
        "quick": _quick_items(ctx.store.root),
        "planning_error": plan.get("error"),
        "groups": sorted({c["group"] for c in changes if c["group"]}, key=lambda name: (name.casefold(), name)),
        "changes": changes,
        "rejected": [{"id": c["id"], "title": c["title"], "rejected_at": c["rejection"]["at"],
                      "reason": c["rejection"]["reason"], "path": c["path"]}
                     for c in sorted(changes, key=lambda c: str(c["rejection"]["at"] if c["rejection"] else ""),
                                     reverse=True) if c["phase"] == "rejected" and c["rejection"]],
        "tasks": [_shown(row) for row in rows],
        "approval_categories": [{"name": name, "description": category.get("description")}
                                for name, category in categories.items()],
        "providers": {"installed": [a for a in config.AGENT_NAMES if trust.installed(a)] or list(config.AGENT_NAMES),
                      "agent": cfg["agents"]["lead"] or None, "reviewer": cfg["agents"]["reviewer"] or None},
    }


# What the board reuses between collects: all of it bounded by the repository's tasks.
_rows: dict[tuple[str, str], tuple[tuple[Any, ...], float, dict[str, Any]]] = {}
_sensitive_cache: dict[tuple[str, str], tuple[tuple[Any, ...], list[dict[str, Any]]]] = {}
_ci_cache: dict[tuple[str, str], tuple[float, float, dict[str, Any] | None]] = {}
_scan_cache: dict[tuple[str, str], tuple[float, float, dict[str, Any] | None]] = {}
# When GitHub was last asked whether a ready-to-merge task's PR is merged, and why it could not be.
_merge_checks: dict[tuple[str, str], tuple[float, str, str | None]] = {}  # (monotonic, iso time, error)


# What the page never reads of a task row (`status --json` keeps them) and of its runs.
UNREAD_ROW = {"review_runs", "memory_policy", "workspace", "reviews", "finding_status", "depends_on"}
UNREAD_RUN = {"started"}


def _quick_items(state_dir: Path) -> list[dict[str, Any]]:
    """Open and published quick changes, plus the last 5 merged (newest first)."""
    try:
        entries = [e for e in reversed(quick_records.read(state_dir)["entries"]) if isinstance(e, dict)]
    except FactoryError:
        return []
    recent = iso(time.time() - QUICK_OPEN_DAYS * 86400)  # an older open one was forgotten
    active = [e for e in entries if e.get("state") == "published"
              or (e.get("state") == "open" and str(e.get("started_at")) >= recent)]
    merged = [e for e in entries if e.get("state") == "merged"][:5]
    items: list[dict[str, Any]] = []
    for e in (*active, *merged):
        proof = e.get("proof")
        shown_proof = (
            {"before": proof.get("before"), "after": proof.get("after")}
            if isinstance(proof, dict) else None
        )
        items.append({
            "id": e.get("id"),
            "what": e.get("what"),
            "why": e.get("why"),
            "branch": e.get("branch"),
            "state": e.get("state"),
            "started_at": e.get("started_at"),
            "finished_at": e.get("finished_at"),
            "checks": e.get("checks"),
            "proof": shown_proof,
            "review": e.get("review"),
            "pull_request": e.get("pull_request"),
            "commit": e.get("commit"),
        })
    return items


def _shown(row: dict[str, Any]) -> dict[str, Any]:
    shown = {k: v for k, v in row.items() if k not in UNREAD_ROW}
    shown["runs"] = [{k: v for k, v in run.items() if k not in UNREAD_RUN} for run in row["runs"]]
    return shown


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _workspace_head(workspace: Path, heads: dict[Path, str] | None) -> str | None:
    if heads is not None:
        head = heads.get(workspace.resolve())
        if head is not None:
            return head
    return git.head(workspace)


def _row(task: dict[str, Any], record: dict[str, Any] | None, live: str | None, missing: bool | None,
         cfg: dict[str, Any], ctx: tasks.Context, stamps: tuple[Any, ...],
         heads: dict[Path, str] | None = None) -> dict[str, Any]:
    """`task_row` and `_details`, reused while the task's state, definition, design, config, base and
    (for an active task) workspace commit stay the same: the review gates cost several git calls.
    What Orca says and what depends on the clock is set every time."""
    merged = record is not None and record["state"] == "done"  # its reviews no longer matter: skip their git calls

    def compute() -> dict[str, Any]:
        row = tasks.task_row(task, record, live, missing, cfg, ctx, review_status=not merged)
        row.update(_details(task, record))
        row.update(_intro(task, ctx))
        return row

    if record is None:  # no git calls, and it depends on other tasks
        return compute()
    workspace = tasks.workspace_path(record) if record.get("workspace") else None
    exists = workspace is not None and workspace.is_dir()
    head = _workspace_head(workspace, heads) if workspace and exists and record["state"] in tasks.ACTIVE else None
    key = (*stamps, _stamp(ctx.main_checkout / task["design"]), exists, head, task)
    cache_key = (str(ctx.store.root), task["id"])
    cached = _rows.get(cache_key)
    if cached is None or cached[0] != key or time.monotonic() - cached[1] >= ROW_SECONDS:
        row = compute()
        _rows[cache_key] = (key, time.monotonic(), row)
        return dict(row)
    attempt = tasks.last_attempt(record)
    checkpoint = record.get("last_checkpoint") or {}
    return {**cached[2], "liveness": live, "broken_link": missing,
            "minutes_since_checkpoint": tasks._minutes_since(checkpoint.get("at") or attempt.get("started_at"))}


def _approval_waiting(record: dict[str, Any] | None) -> bool:
    """Whether the lead is inside `task wait --approval` (the record carries when that wait ends)."""
    until = ((record or {}).get("approval_wait") or {}).get("until")
    try:
        return isinstance(until, str) and parse_stamp(until).timestamp() > time.time()
    except (ValueError, TypeError):
        return False


def _sensitive(task_id: str, record: dict[str, Any] | None, cfg: dict[str, Any], ctx: tasks.Context,
               stamps: tuple[Any, ...], heads: dict[Path, str] | None = None) -> list[dict[str, Any]]:
    """The sensitive categories an active task touches (see `tasks.sensitive_state`), reused while its
    record, config, base, workspace commit and uncommitted paths stay the same."""
    if not (cfg["approvals"]["categories"] and record and record.get("workspace")):
        return []
    cwd = tasks.workspace_path(record)
    base = ctx.base()
    if not cwd.is_dir() or base is None:
        return []
    try:
        # read here, not from the poll's map: this cache has no expiry, so its key must be today's commit
        key = (*stamps, git.head(cwd), tuple(git.pending_paths(cwd)))
        cache_key = (str(ctx.store.root), task_id)
        cached = _sensitive_cache.get(cache_key)
        if cached and cached[0] == key:
            return cached[1]
        found = tasks.sensitive_state(record, base, cwd, cfg)
    except FactoryError:  # the board shows the task anyway
        return []
    _sensitive_cache[cache_key] = (key, found)
    return found


def _prune(ctx: tasks.Context, task_ids: Any) -> None:
    """Forget the tasks this repository no longer has."""
    root = str(ctx.store.root)
    stale: set[tuple[str, str]] = {k for k in [*_rows, *_ci_cache, *_scan_cache, *_merge_checks, *_sensitive_cache]
                                 if k[0] == root and k[1] not in task_ids}
    for key in stale:
        _rows.pop(key, None)
        _ci_cache.pop(key, None)
        _scan_cache.pop(key, None)
        _merge_checks.pop(key, None)
        _sensitive_cache.pop(key, None)


def _ci(ctx: tasks.Context, task_id: str, record: dict[str, Any]) -> dict[str, Any] | None:
    """The CI of a published task waiting to be merged, asked to `gh` at most once per `CI_SECONDS`
    unless the task changed."""
    if not record.get("published_at") or (record.get("pull_request") or {}).get("closed"):
        return None
    key, changed = (str(ctx.store.root), task_id), _state_mtime(ctx, task_id)
    cached = _ci_cache.get(key)
    if cached and cached[0] == changed and time.monotonic() - cached[1] < CI_SECONDS:
        return cached[2]
    ci = tasks.ci_status(record, ctx)
    _ci_cache[key] = (changed, time.monotonic(), ci)
    return ci


def _code_scanning(ctx: tasks.Context, task_id: str, record: dict[str, Any]) -> dict[str, Any] | None:
    """The new code scanning alerts of a published task's PR, asked to `gh` at most once per `CI_SECONDS`
    unless the task changed (and never when `[git] code_scanning` is `off`)."""
    if not record.get("published_at") or (record.get("pull_request") or {}).get("closed"):
        return None
    key, changed = (str(ctx.store.root), task_id), _state_mtime(ctx, task_id)
    cached = _scan_cache.get(key)
    if cached and cached[0] == changed and time.monotonic() - cached[1] < CI_SECONDS:
        return cached[2]
    scan = tasks.code_scanning_status(record, ctx)
    _scan_cache[key] = (changed, time.monotonic(), scan)
    return scan


def _fetch_ci(ctx: tasks.Context, records: dict[str, Any]) -> None:
    """Ask the CI answers that are due a few at a time, so `_ci` then finds them."""
    due = [(task_id, record) for task_id, record in records.items() if record and record["state"] == "to_merge"]
    if len(due) > 1:
        with ThreadPoolExecutor(max_workers=CI_WORKERS) as pool:
            list(pool.map(lambda item: (_ci(ctx, *item), _code_scanning(ctx, *item)), due))


def _waits_for_merge(record: dict[str, Any] | None) -> bool:
    """A task ready to merge, with an open pull request: only these are asked to GitHub at the fast pace."""
    pull_request = (record or {}).get("pull_request") or {}
    return bool(record and record["state"] == "to_merge" and pull_request.get("number")
                and not pull_request.get("closed"))


def _check_merge(ctx: tasks.Context, task_id: str) -> tuple[dict[str, Any], list[str]]:
    """Ask GitHub about the task's pull request now and remember what happened, `gh` failing included."""
    key = (str(ctx.store.root), task_id)
    try:
        found = tasks.check_pull_request(task_id, ctx)
    except FactoryError as exc:
        _merge_checks[key] = (time.monotonic(), iso(time.time()), mask_secrets(exc.message))
        raise
    _merge_checks[key] = (time.monotonic(), iso(time.time()), None)
    return found


def _watch_merges(ctx: tasks.Context) -> list[str]:
    """Notice a merge on GitHub soon: ask about each ready-to-merge task's pull request when its last
    answer is `MERGE_WAIT_SECONDS` old. One call per task at a time, never for any other task."""
    root, now_ = str(ctx.store.root), time.monotonic()
    due: list[str] = []
    for task_id in tasks.catalog(ctx, sync=False):
        cached = _merge_checks.get((root, task_id))
        stale = cached is None or now_ - cached[0] >= MERGE_WAIT_SECONDS
        if stale and _waits_for_merge(ctx.store.read_task(task_id)):
            due.append(task_id)

    def ask(task_id: str) -> list[str]:
        try:
            return _check_merge(ctx, task_id)[1]
        except FactoryError:
            return []  # remembered: the card says it cannot check

    if not due:
        return []
    with ThreadPoolExecutor(max_workers=CI_WORKERS) as pool:
        return [w for found in pool.map(ask, due) for w in found]


def _merge_wait(ctx: tasks.Context, task_id: str, record: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the card says of a task waiting for its merge: when GitHub was last asked and, if it could
    not be, why."""
    if not _waits_for_merge(record):
        return None
    cached = _merge_checks.get((str(ctx.store.root), task_id))
    return {"checked_at": cached[1] if cached else None, "error": cached[2] if cached else None}


def _state_mtime(ctx: tasks.Context, task_id: str) -> float:
    try:
        return (ctx.store.root / f"{task_id}.json").stat().st_mtime
    except OSError:
        return 0.0


def _number(task_id: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", task_id))


def _order(row: dict[str, Any]) -> tuple[Any, ...]:
    """Cards in each column: in Planning and To do what can start first (ready, then pending, by
    id); the most recent first everywhere else (merged most recently, for done)."""
    if row["column"] in ("planning", "todo"):
        return (row["column"], row["state"] != "ready", 0.0, _number(row["id"]))
    recent = (row.get("merged_at") if row["column"] == "done" else None) or row.get("updated_at")
    return (row["column"], False, -_epoch(recent), _number(row["id"]))


def _epoch(timestamp: str | None) -> float:
    """Seconds of an ISO timestamp; 0 (oldest) when there is none."""
    try:
        return parse_stamp(str(timestamp)).timestamp()
    except ValueError:
        return 0.0


# The starts the board is running (in memory, so every tab and a reload see them) and the last one that
# failed, per task, until Start is pressed again or the person dismisses it.
_starts: dict[tuple[str, str], dict[str, Any]] = {}
_starts_lock = threading.Lock()


def begin_start(state_dir: Path, body: dict[str, Any], ctx: tasks.Context) -> str:
    """Record that a Start of this task is running, or refuse a second one. Returns the task id."""
    task_id = design.full_id(_text(body, "task"))
    agent = _agent(body, "agent")
    _agent(body, "reviewer")
    key = (str(state_dir), task_id)
    with _starts_lock:
        if (_starts.get(key) or {}).get("since"):
            raise FactoryError("start_running", f"{task_id} is already starting", EXIT_CONFLICT)
        _starts[key] = {"since": now(), "agent": agent or config.load_config(
            ctx.main_checkout / ".factory" / "config.toml")["agents"]["lead"] or None}
    return task_id


def end_start(state_dir: Path, task_id: str, error: FactoryError | None = None) -> None:
    """The start ended: forget it, and keep why it failed. A refusal that is not a failed start (the
    task is claimed, not ready or unknown) is not kept."""
    with _starts_lock:
        key = (str(state_dir), task_id)
        if error is None or error.code in ("task_claimed", "task_not_ready", "task_not_found"):
            _starts.pop(key, None)
        else:
            _starts[key] = {"failed": {"reason": mask_secrets(error.message), "at": now()}}


def _dismiss_start(state_dir: Path, task_id: str) -> None:
    with _starts_lock:
        if "failed" in (_starts.get((str(state_dir), task_id)) or {}):
            del _starts[(str(state_dir), task_id)]


def _mark_start(row: dict[str, Any], state_dir: Path) -> None:
    """`starting` (since when) while a Start runs, `start_failed` (reason, at) after one failed."""
    with _starts_lock:
        found = _starts.get((str(state_dir), row["id"]))
    row["starting"], row["start_failed"] = None, None
    if not found:
        return
    if found.get("since"):
        row["starting"] = {"since": found["since"]}
        row["agent"] = row.get("agent") or found.get("agent")
    elif row["state"] in ("pending", "ready") or (row["state"] == "in_progress" and row["liveness"] != "alive"):
        row["start_failed"] = found["failed"]


def _column(row: dict[str, Any]) -> str:
    """Planning until the person sends a task to To do; then the state of its work. A blocked or
    interrupted task stays In progress (marked); a finished one waits In review to be merged."""
    state = row["state"]
    if row.get("starting"):  # Start was pressed: it is In progress at once, while its workspace is made
        return "in_progress"
    if state in ("pending", "ready"):
        return "todo" if row["todo"] else "planning"
    if state in ("in_progress", "blocked", "interrupted"):
        return "in_progress"
    if state in ("in_review", "to_merge"):
        return "in_review"
    return "done" if state == "done" else "planning"


def _approval_attention(row: dict[str, Any]) -> dict[str, str] | None:
    """An approval that expired, or a sensitive category the lead waits for the person to approve.
    A task that merely touches a category while its agent works only carries a quiet tag."""
    found = row.get("sensitive") or []
    for item in found:
        if item["state"] == "outdated":
            return {"kind": "approval_expired",
                    "text": f"Approval expired: {', '.join(item['changed'] or item['files'])} changed"}
    if row.get("approval_waiting"):
        for item in found:
            if item["state"] == "needed":
                return {"kind": "category_approval",
                        "text": f"Approve '{item['category']}' to continue: {', '.join(item['files'])}"}
    return None


def _attention(row: dict[str, Any]) -> dict[str, str] | None:
    """What the person has to do for this task, if anything: its kind and the words to show."""
    state, reason = row["state"], str(row.get("reason") or "")
    pull_request = row.get("pull_request") or {}
    if row.get("start_failed"):
        return {"kind": "start_failed", "text": f"Did not start: {row['start_failed']['reason']}"}
    if row["broken_link"]:
        return {"kind": "workspace_missing", "text": "Its workspace folder is gone: recover it with /factory-status"}
    if row.get("needs_you") and row["liveness"] == "finished":  # a setup that failed: its agent never started
        return {"kind": "needs_you", "text": row["needs_text"]}
    if state == "blocked":
        if reason == task_states.REASON:
            return {"kind": reason, "text": limit_text.describe(row.get("limit"))}
        if reason == task_states.DESIGN_CHANGED:
            return {"kind": "design_changed", "text": "The design changed: approve it again to continue"}
        if reason == "design_change_requested":
            return {"kind": "design_change_requested", "text": "Waiting for the design change"}
        if reason == task_states.PAUSED:
            return {"kind": "paused", "text": "Paused by you: continue in its terminal"}
        if reason == task_states.REVIEW_NOT_CONVERGING:
            return {"kind": "review_stuck", "text": "Its reviews do not converge: decide how to go on"}
        att: dict[str, str] = {"kind": "blocked", "text": f"Stopped: {reason}"}
        if suggestion := row.get("blocked_suggestion"):
            att["suggestion"] = str(suggestion)
        return att
    if state == "interrupted":
        return {"kind": "interrupted",
                "text": "Its lead agent stopped before finishing: recover it with /factory-status"}
    if row["liveness"] == "finished":
        return {"kind": "lead_closed", "text": "Its lead agent's terminal is closed: recover it with /factory-status"}
    if row["design_changed"]:
        return {"kind": "design_changed", "text": "The design changed: approve it again to continue"}
    if found := _approval_attention(row):
        return found
    if row.get("needs_you"):
        if any(r.get("kind") == "agent" and r.get("state") == "error" and r.get("error_kind") == "account"
               for r in row.get("runs") or ()):
            return {"kind": "agent_account", "text": row["needs_text"]}
        return {"kind": "needs_you", "text": row["needs_text"]}
    if state == "to_merge":
        if pull_request.get("closed"):
            return {"kind": "pr_closed", "text": f"PR #{pull_request.get('number')} was closed without merging"}
        status = (row.get("ci") or {}).get("status")
        if status == "failed":
            return {"kind": "ci_failed", "text": f"PR #{pull_request.get('number')}: CI failed, do not merge it"}
        if status == "pending":
            return None
        scanning = row.get("code_scanning") or {}
        if scanning.get("blocked"):
            count = scanning["count"]
            return {"kind": "code_scanning_blocked",
                    "text": f"Auto-merge stopped: {count} new code scanning alert{'s' if count != 1 else ''} "
                            f"on PR #{pull_request.get('number')}"}
        if pull_request.get("number"):
            return {"kind": "ready_to_merge", "text": f"Ready to merge: review PR #{pull_request['number']}"}
        if row.get("verify_lock"):  # not finished while a verify runs or waits
            return None
        if row.get("unpublished"):
            return {"kind": "unpublished", "text": "Not published"}
        return {"kind": "ready_to_merge", "text": f"Finished: {row.get('next_step') or 'publish it'}"}
    return None


def _designer_asks(agent: dict[str, Any] | None) -> dict[str, str] | None:
    """What a live designer needs from the person (a question, a permission, a limit), else None."""
    needs = activity.needing([agent]) if agent else None
    return {"kind": "needs_you", "text": activity.needs_words(needs, "The designer")} if needs else None


def _change_attention(change: dict[str, Any], designer: dict[str, Any] | None) -> dict[str, str] | None:
    """What the person has to do for this change: answer its designer, or approve its design."""
    if change["phase"] in ("in_design", "awaiting_approval") and (asks := _designer_asks(designer)):
        return asks
    if change["phase"] == "awaiting_approval":
        if change.get("revising"):  # its designer is at work on the person's request: nothing to do yet
            return None
        if change["reapproval"]:
            return {"kind": "design_changed", "text": "The design changed: read it and approve it again"}
        critique = change.get("critique") or {}
        if critique.get("status") == "running":
            return {"kind": "design_ready", "text": "The design is ready, but its review is still running"}
        if critique.get("blockers"):
            count = len(critique["blockers"])
            return {"kind": "design_ready",
                    "text": f"The design is ready, but its review found {count} blocker{'' if count == 1 else 's'}"}
        return {"kind": "design_ready", "text": "The design is ready: read it and approve it"}
    return None


def _idea_agent(idea: dict[str, Any], run_index: dict[tuple[str, str], list[dict[str, Any]]]) -> dict[str, Any]:
    """The agent designing an idea: its state (`agent`) and what it needs from the person (`attention`).
    A designer that ended is not shown as running: its `agent.active` is false."""
    agent = activity.designer(run_index, idea.get("id")) if idea.get("state") == "designing" else None
    return {"agent": _shown_agent(agent), "attention": _designer_asks(agent)}


def _shown_agent(agent: dict[str, Any] | None) -> dict[str, Any] | None:
    keys = ("run", "role", "provider", "state", "detail", "active", "last_activity", "can_reply", "event_at")
    return {k: agent[k] for k in keys} if agent else None


def _details(task: dict[str, Any], record: dict[str, Any] | None) -> dict[str, Any]:
    record = record or {}
    stored = record.get("acceptance") or {}
    attempt = tasks.last_attempt(record)
    notes = record.get("notes") or []
    return {
        "criteria": [{"id": ac, "how": verification.describe(how),
                      "status": (stored.get(ac) or {}).get("status", "pending"),
                      "evidence": (stored.get(ac) or {}).get("evidence")}
                     for ac, how in task["acceptance"].items()],
        "checks": (record.get("checks") or {}).get("status"),
        "checks_quick_ci": tasks.deferred_quick_passed(record),
        "checks_failed": [str(run.get("id")).removeprefix("check:").removeprefix("ac:").removeprefix("verification:")
                          for run in record.get("verification_runs") or []
                          if run.get("status") in ("failed", "not_run")],
        "review_details": [{"type": r["type"], "round": r["round"], "verdict": r["verdict"],
                            "reviewer": r.get("reviewer"), "commit": r["commit"][:8], "at": r.get("at"),
                            "findings": [{"severity": f.get("severity"), "file": f.get("file"),
                                          "problem": mask_secrets(str(f.get("problem", "")))}
                                         for f in r.get("findings", [])]}
                           for r in record.get("reviews", [])],
        "required_reviews": ["review"] if task.get("review") else [],
        "complexity": task.get("complexity"),
        "model": attempt.get("model"),
        "reviewer_model": attempt.get("reviewer_model"),
        "attempts": len(record.get("attempts") or []),
        "started_at": attempt.get("started_at"),
        "notes": [{"at": n["at"], "text": mask_secrets(str(n["text"])),
                   "pause": n.get("pause", False), "read": n["read"]}
                  for n in notes[-5:]],
        "unread_notes": sum(1 for n in notes if not n["read"]),
        "blocked_suggestion": record.get("blocked_suggestion"),
        "blocked_detail": mask_secrets(str(record["blocked_detail"])) if record.get("blocked_detail") else None,
    }


def _intro(task: dict[str, Any], ctx: tasks.Context) -> dict[str, Any]:
    """How the task panel opens: the task's brief, or the change's goal when it has none, and what it
    touches (its `scope`)."""
    text: str | None = str(task["brief"]).strip() if task.get("brief") else None
    source = "brief" if text else None
    if not text:
        path = ctx.main_checkout / task["design"]
        text = _summary(design_model.normalize(path.read_text(encoding="utf-8"))) if path.is_file() else None
        source = "goal" if text else None
    return {"intro": mask_secrets(text) if text else None, "intro_source": source,
            "scope": [mask_secrets(str(g)) for g in task.get("scope") or []],
            "needs": [str(d) for d in task.get("depends_on") or []]}


def _changes(ctx: tasks.Context, rows: list[dict[str, Any]], groups: dict[str, str],
             cfg: dict[str, Any], designers: dict[str, Any]) -> list[dict[str, Any]]:
    """Every change as a feature: its phase, group, a summary of its goal and its tasks (those of
    a design not approved yet are only proposed)."""
    awaiting = set(tasks.awaiting_approval(ctx))
    approved = {change_id: design_model.approved_task_ids(folder)
                for change_id, folder in design_model.change_folders(ctx.changes_dir)}
    found = []
    for change_id, folder in design_model.change_folders(ctx.changes_dir):
        path = folder / "design.md"
        text = design_model.normalize(path.read_text(encoding="utf-8")) if path.exists() else None
        own = [r for r in rows if r["change"] == change_id]
        known = {r["id"] for r in own}
        title = design.TITLE.search(text) if text else None
        approval = design_model.approval_of(folder)
        criteria, proposed, problems = 0, [], 0
        if text is not None and change_id not in awaiting:  # approved: count its criteria, no validation
            criteria = sum(1 for line in (design_model.section(text, "Acceptance criteria") or "").splitlines()
                           if design.AC_LINE.match(line))
        elif text is not None:
            others = {task_id for other, ids in approved.items() if other != change_id for task_id in ids}
            try:
                parsed = design.parse_design(text, change_id, others, cfg["checks"])
                criteria = len(parsed["acceptance_criteria"])
                proposed = [{"id": str(t["id"]), "title": t.get("title"), "depends_on": t.get("depends_on", []),
                             "complexity": t.get("complexity")} for t in parsed["tasks"] if str(t["id"]) not in known]
            except FactoryError as exc:  # a design being written: show it, with how many problems remain
                problems = len(exc.details) or 1
        if (folder / "rejection.json").exists():
            phase = "rejected"
        elif text is None or (change_id in awaiting and problems):  # approving it would fail
            phase = "in_design"
        elif change_id in awaiting:
            phase = "awaiting_approval"
        elif own and all(r["state"] == "done" for r in own):
            phase = "done"
        elif any(r["state"] not in ("pending", "ready") for r in own):
            phase = "in_development"
        else:
            phase = "approved"
        critique = design.critique_status(change_id, ctx.store.root, text) if text and phase == "awaiting_approval" \
            else None
        found.append({"id": change_id,
                      "title": title.group(1).strip() if title else _idea_title(designers.get(change_id), folder.name),
                      "group": groups.get(change_id), "phase": phase,
                      "reapproval": phase == "awaiting_approval" and approval is not None,
                      "summary": _summary(text) if text else None, "criteria_count": criteria,
                      "problems_count": problems, "tasks": [r["id"] for r in own], "proposed": proposed,
                      "rejection": _rejection(folder) if phase == "rejected" else None,
                      "critique": critique,
                      "critique_warnings": design.critique_warnings(change_id, critique) if critique else [],
                      "path": f".factory/changes/{folder.name}/design.md"})
    return found


def _rejection(folder: Path) -> dict[str, Any]:
    """When, how and why a change was rejected, masked, for the page's Rejected section."""
    try:
        data = json.loads((folder / "rejection.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    data = data if isinstance(data, dict) else {}
    return {"at": data.get("rejected_at"), "method": data.get("method"),
            "reason": mask_secrets(str(data.get("reason") or ""))}


def _idea_title(designer: Any, folder_name: str) -> str:
    """The title of a change whose design has none yet: the title or text of the idea it came from,
    else its folder's."""
    title = designer.get("title") if isinstance(designer, dict) else None
    text = designer.get("text") if isinstance(designer, dict) else None
    chosen = title if isinstance(title, str) and title.strip() else text
    line = " ".join(chosen.split()) if isinstance(chosen, str) else ""
    if not line:
        return _folder_title(folder_name)
    return mask_secrets(line if len(line) <= TITLE_CHARS else line[:TITLE_CHARS - 1].rstrip() + "…")


def _folder_title(name: str) -> str:
    """`CHG-15-email-reminder` -> `Email reminder`: the title of a change whose design is not written yet."""
    match = design_model.CHANGE_FOLDER.match(name)
    slug = match.group(3) if match else None
    return slug.replace("-", " ").capitalize() if slug else name


def _summary(text: str) -> str | None:
    """The first paragraph of the design's goal, as plain text."""
    body = design_model.section(text, "Goal and scope") or design_model.section(text, "Context") or ""
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    for paragraph in re.split(r"\n\s*\n", body):
        plain = " ".join(line.strip().lstrip("-* ").strip() for line in paragraph.splitlines() if line.strip())
        plain = re.sub(r"[`*_]", "", plain).strip()
        if plain:
            return mask_secrets(plain if len(plain) <= SUMMARY_CHARS else plain[:SUMMARY_CHARS - 1].rstrip() + "…")
    return None


def _can_continue(task: dict[str, Any], record: dict[str, Any] | None, missing: bool,
                  run_index: dict[tuple[str, str], list[runs.Run]]) -> bool:
    """Whether `task resume` can continue this task's lead session right now, from the runs already read."""
    if record is None or not task["approved"] or missing or not record.get("workspace"):
        return False
    if record["state"] not in ("interrupted", *task_states.WORKING):
        return False
    lead_id = tasks.last_attempt(record).get("run")
    if not lead_id:
        return False
    lead = next((r for r in run_index.get(("task", task["id"]), []) if r["id"] == lead_id), None)
    if lead is None or not lead.get("session_id"):
        return False
    live = runs.liveness(lead)
    return live == "finished" if record["state"] in task_states.WORKING else live != "alive"


def design_text(ctx: tasks.Context, change_id: str) -> dict[str, Any]:
    """A change's `design.md`, masked, for the page's design reader."""
    change_id = design.full_id(change_id)
    folder = design_model.change_folder(ctx.changes_dir, change_id) if design_model.CHANGE_ID.match(change_id) else None
    path = folder / "design.md" if folder else None
    if path is None or not path.exists():
        raise FactoryError("change_not_found", f"{change_id} has no design yet", EXIT_PRECONDITION)
    text = path.read_text(encoding="utf-8")
    title = design.TITLE.search(design_model.normalize(text))
    return {"id": change_id, "title": title.group(1).strip() if title else change_id, "markdown": mask_secrets(text),
            "summary": design_summary(text)}


def _line(value: Any, limit: int) -> str:
    plain = re.sub(r"[`*_]", "", " ".join(str(value).split()))
    return mask_secrets(plain if len(plain) <= limit else plain[:limit - 1].rstrip() + "…")


def design_summary(text: str) -> dict[str, Any] | None:
    """What a person reads first in a design, built from the design alone and without validating it: the
    first lines of its goal, its tasks as short lines and its acceptance criteria. A part that is missing or
    does not parse is left empty; None when nothing could be built. Masked."""
    text = design_model.normalize(text)
    body = re.sub(r"<!--.*?-->", "", design_model.section(text, "Goal and scope") or "", flags=re.DOTALL)
    lines = [_line(line.strip().lstrip("-* ").strip(), 200) for line in body.splitlines() if line.strip()]
    goal = "\n".join(line for line in lines[:3] if line) or None
    found: list[dict[str, Any]] = []
    try:
        block = design._task_block(text, [])
    except Exception:  # noqa: BLE001 - a design being written may have anything in its task block
        block = None
    for task in block or []:
        if not task.get("id"):
            continue
        brief = next((ln.strip() for ln in str(task.get("brief") or "").splitlines() if ln.strip()), "")
        needs = task.get("depends_on")
        review = task.get("review")
        found.append({"id": _line(task["id"], 40), "title": _line(task.get("title") or "", 120),
                      "brief": _line(brief, 200) or None,
                      "complexity": _line(task["complexity"], 20) if task.get("complexity") else None,
                      "review": None if review is None else bool(review),
                      "depends_on": [_line(d, 40) for d in needs] if isinstance(needs, list) else []})
    criteria = [{"id": m.group(1), "text": _line(m.group(2), 240)}
                for line in (design_model.section(text, "Acceptance criteria") or "").splitlines()
                if (m := design.AC_LINE.match(line))]
    if not (goal or found or criteria):
        return None
    return {"goal": goal, "tasks": found, "criteria": criteria}


def run_conversation(state_dir: Path, run_id: str) -> dict[str, Any]:
    """The masked tail of a run's conversation transcript, for `GET /api/conversation`."""
    run_id = run_id.strip()
    if not run_id:
        raise FactoryError("invalid_run_id", "'run' is required", EXIT_USAGE)
    run = runs.read(state_dir, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION)
    return conversation.tail(run)


def task_tokens(state_dir: Path, task_id: str) -> dict[str, Any]:
    """What a task has cost in tokens, by role and kind, for `GET /api/tokens`."""
    task_id = task_id.strip()
    if not task_id:
        raise FactoryError("invalid_task_id", "'task' is required", EXIT_USAGE)
    if TaskStore(state_dir).read_task(task_id) is None:
        raise FactoryError("task_not_found", f"no task '{task_id}'", EXIT_PRECONDITION)
    return tokens.for_task(state_dir, task_id)


TIMELINE_EVENT_LIMIT = 500
_TIMELINE_SKIP = frozenset({
    "claim", "setup", "submit", "review_requested", "review_launch", "review_cancelled",
    "finish_notes", "category_approved", "cleanup", "cleanup_kept", "session_attached",
    "deploy_observed", "refresh_manual", "verify_manual", "resume_failed", "awaiting_merge",
})


def _duration_seconds(start: Any, end: Any) -> float | None:
    if not isinstance(start, str) or not isinstance(end, str) or not start or not end:
        return None
    try:
        delta = (datetime.fromisoformat(end.replace("Z", "+00:00"))
                 - datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds()
    except ValueError:
        return None
    return round(delta, 1) if delta >= 0 else None


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def _as_str(val: Any, default: str = "") -> str:
    return val if isinstance(val, str) else default


def _last_dict(items: Any) -> dict[str, Any]:
    lst = _as_list(items)
    return _as_dict(lst[-1]) if lst else {}


def _last_attempt_provider(state: dict[str, Any]) -> tuple[str | None, str | None]:
    attempt = _last_dict(state.get("attempts"))
    agent = attempt.get("agent")
    model = attempt.get("model")
    return (agent if isinstance(agent, str) else None, model if isinstance(model, str) else None)


def _timeline_step(event_name: str, at: str, state: dict[str, Any],
                   prev_verify_passed: bool) -> tuple[dict[str, Any] | None, bool, bool]:
    """Return `(step, is_routine, verify_passed)` for one event, or `(None, False, prev)` to skip."""
    if event_name in _TIMELINE_SKIP:
        return None, False, prev_verify_passed
    provider, model = _last_attempt_provider(state)
    if event_name == "launch":
        what = f"Launched {provider}" if provider else "Launched"
        if model:
            what += f" ({model})"
        return {"what": what, "who": {"role": "lead", "provider": provider}, "when": at}, False, prev_verify_passed
    if event_name == "rework":
        last = _last_dict(state.get("rework"))
        feedback = last.get("feedback") if isinstance(last.get("feedback"), str) else ""
        what = f"Changes asked for: {feedback}" if feedback else "Changes asked for"
        when = last.get("at") if isinstance(last.get("at"), str) else at
        return {"what": what, "who": {"role": "person", "provider": None}, "when": when,
                "stand_out": True, "tone": "amber"}, False, False
    if event_name == "checkpoint":
        return {"what": "checkpoint", "who": {"role": "lead", "provider": None}, "when": at}, True, prev_verify_passed
    if event_name == "verify":
        checks = _as_dict(state.get("checks"))
        status = _as_str(checks.get("status"), "unknown")
        runs_list = _as_list(state.get("verification_runs"))
        secs = [r["seconds"] for r in runs_list if isinstance(r, dict) and isinstance(r.get("seconds"), (int, float))]
        passed = status == "passed"
        what = "Verify passed" if passed else f"Verify {status}"
        when = _as_str(checks.get("at"), at)
        step: dict[str, Any] = {"what": what, "who": {"role": "lead", "provider": None}, "when": when}
        if secs:
            step["seconds"] = round(sum(secs), 1)
        if not passed and status != "unknown":
            step["stand_out"] = True
            step["tone"] = "red"
        return step, (passed and prev_verify_passed), passed
    if event_name == "review":
        rev = _last_dict(state.get("reviews"))
        rtype = _as_str(rev.get("type"), "review")
        label = "Review" if rtype == "review" else f"{rtype.capitalize()} review"
        verdict = rev.get("verdict") if isinstance(rev.get("verdict"), str) else None
        findings = _as_list(rev.get("findings"))
        reviewer = rev.get("reviewer") if isinstance(rev.get("reviewer"), str) else None
        if verdict == "pass":
            what = f"{label} passed"
        elif verdict:
            what = f"{label} failed · {len(findings)} finding{'s' if len(findings) != 1 else ''}"
        else:
            what = label
        when = _as_str(rev.get("at"), at)
        step = {"what": what, "who": {"role": "reviewer", "provider": reviewer}, "when": when}
        run_id = rev.get("run_id")
        rev_runs = _as_list(state.get("review_runs"))
        matched = next((r for r in rev_runs if isinstance(r, dict) and r.get("id") == run_id), None) if run_id else None
        if matched:
            seconds = _duration_seconds(matched.get("requested_at"), matched.get("completed_at") or when)
            if seconds is not None:
                step["seconds"] = seconds
        if verdict and verdict != "pass":
            step["stand_out"] = True
            step["tone"] = "red"
        elif verdict == "pass":
            step["tone"] = "green"
        return step, False, prev_verify_passed
    if event_name == "publish":
        pr = _as_dict(state.get("pull_request"))
        num = pr.get("number")
        what = f"Published PR #{num}" if num is not None else "Published"
        when = _as_str(state.get("published_at"), at)
        return {"what": what, "who": {"role": "lead", "provider": provider}, "when": when}, False, prev_verify_passed
    if event_name == "merged":
        pr = _as_dict(state.get("pull_request"))
        num = pr.get("number")
        what = f"Merged PR #{num}" if num is not None else "Merged"
        when = _as_str(state.get("merged_at"), at)
        return {"what": what, "who": {"role": "person", "provider": None}, "when": when,
                "tone": "green"}, False, prev_verify_passed
    if event_name == "pr_closed":
        return {"what": "PR closed without merging", "who": {"role": "person", "provider": None}, "when": at,
                "stand_out": True, "tone": "red"}, False, prev_verify_passed
    if event_name == "finish":
        return {"what": "Finished", "who": {"role": "lead", "provider": provider}, "when": at,
                "tone": "green"}, False, prev_verify_passed
    if event_name in ("note", "pause_note"):
        last = _last_dict(state.get("notes"))
        text = last.get("text") if isinstance(last.get("text"), str) else ""
        prefix = "Paused with note" if event_name == "pause_note" else "Note"
        what = f"{prefix}: {text}" if text else prefix
        when = last.get("at") if isinstance(last.get("at"), str) else at
        step = {"what": what, "who": {"role": "person", "provider": None}, "when": when}
        if event_name == "pause_note":
            step["stand_out"] = True
            step["tone"] = "amber"
        return step, False, prev_verify_passed
    simple: dict[str, tuple[str, str, bool, str | None]] = {
        "block": (f"Blocked: {state.get('blocked_reason')}" if state.get("blocked_reason") else "Blocked",
                  "person", True, "red"),
        "unblock": ("Unblocked", "person", False, None),
        "interrupted": ("Interrupted", "lead", True, "red"),
        "recover": ("Recovered", "person", False, None),
        "design_changed": ("Design changed", "person", True, "amber"),
        "reapproved": ("Design reapproved", "person", False, None),
        "resume": ("Resumed", "lead", False, None),
    }
    if event_name in simple:
        what, role, stand_out, tone = simple[event_name]
        step = {"what": what, "who": {"role": role, "provider": provider if role == "lead" else None}, "when": at}
        if stand_out:
            step["stand_out"] = True
        if tone:
            step["tone"] = tone
        return step, False, prev_verify_passed
    return None, False, prev_verify_passed


def _build_rounds(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rounds: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    has_launch = False
    routine_count = 0
    routine_when = ""
    prev_verify_passed = False

    def flush_routine() -> None:
        nonlocal routine_count, routine_when
        if routine_count > 0 and current is not None:
            label = f"{routine_count} checkpoint{'s' if routine_count != 1 else ''}"
            current["steps"].append({"what": label, "who": {"role": "lead", "provider": None},
                                     "when": routine_when, "folded": True})
            routine_count = 0
            routine_when = ""

    def start_round(reason: str | None) -> None:
        nonlocal current, has_launch, prev_verify_passed
        flush_routine()
        number = len(rounds) + 1
        label = f"Round {number}" if reason is None else f"Round {number} · {reason}"
        current = {"round": number, "label": label, "reason": reason, "steps": []}
        rounds.append(current)
        has_launch = False
        prev_verify_passed = False

    for entry in entries:
        event_name = entry.get("event")
        if not isinstance(event_name, str):
            continue
        at = _as_str(entry.get("at"))
        state = _as_dict(entry.get("state"))
        step, is_routine, prev_verify_passed = _timeline_step(event_name, at, state, prev_verify_passed)
        if step is None:
            continue
        if event_name == "rework":
            start_round("changes asked for")
        elif event_name == "launch" and has_launch:
            start_round("relaunch")
        elif current is None:
            start_round(None)
        assert current is not None
        if event_name == "launch":
            has_launch = True
        if is_routine:
            routine_count += 1
            routine_when = step["when"]
        else:
            flush_routine()
            current["steps"].append(step)

    flush_routine()
    return rounds


def task_timeline(state_dir: Path, task_id: str) -> dict[str, Any]:
    """A task's history as rounds of masked one-line steps, for `GET /api/timeline`."""
    task_id = task_id.strip()
    if not task_id:
        raise FactoryError("invalid_task_id", "'task' is required", EXIT_USAGE)
    if TaskStore(state_dir).read_task(task_id) is None:
        raise FactoryError("task_not_found", f"no task '{task_id}'", EXIT_PRECONDITION)
    path = state_dir / f"{task_id}.events.jsonl"
    truncated = False
    entries: list[dict[str, Any]] = []
    if path.is_file():
        try:
            lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        except (OSError, UnicodeError):
            lines = []
        if len(lines) > TIMELINE_EVENT_LIMIT:
            lines = lines[-TIMELINE_EVENT_LIMIT:]
            truncated = True
        for line in lines:
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                entries.append(parsed)
    result: dict[str, Any] = {"rounds": _build_rounds(entries), "truncated": truncated}
    if truncated:
        result["notice"] = "Older events not shown"
    masked: dict[str, Any] = json.loads(mask_secrets(json.dumps(result)))
    return masked


def page(data: dict[str, Any] | None = None, token: str = "") -> str:
    """The board page; with `data` the board is embedded (a snapshot) and does not poll. `token` is
    the running board's action token: only the live page gets it (a snapshot has no actions)."""
    html = board_page.template()
    embedded = "null" if data is None else _script_json(data)
    return html.replace("__BOARD_DATA__", embedded).replace("__BOARD_TOKEN__", _script_json(token))


def _script_json(value: Any) -> str:
    """JSON safe inside <script>: no "<", ">" or "&" can end it or start a comment."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def snapshot(ctx: tasks.Context, home: Path, out: Path) -> dict[str, Any]:
    data = collect(ctx, home)
    designs = {}  # a snapshot has no server to read a design from: it carries them, masked
    for change in data["changes"]:
        try:
            designs[change["id"]] = design_text(ctx, change["id"])
        except FactoryError:  # no design.md yet
            continue
    data["designs"] = designs
    timelines = {}
    for task in data["tasks"]:
        try:
            timelines[task["id"]] = task_timeline(ctx.store.root, task["id"])
        except FactoryError:
            continue
    data["timelines"] = timelines
    out.write_text(page(data), encoding="utf-8")
    return {"snapshot": str(out)}


# --- What the person can do from the page ---------------------------------------------------------
# A thin transport: each action is exactly the CLI's own call, so every rule (state, validation,
# approval wording) lives in `design`/`tasks`/`planning`, never here.


def act(route: str, body: dict[str, Any], ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Run one board action; a bad or impossible request is a FactoryError, like in the CLI."""
    if route == APPROVE_DESIGN:
        change = design.full_id(_text(body, "change"))
        if not design_model.CHANGE_ID.match(change):
            raise FactoryError("usage_error", f"'{change}' is not a change id (CHG-N)", EXIT_USAGE)
        confirm = body.get("confirm", False)
        if not isinstance(confirm, bool):
            raise FactoryError("usage_error", "'confirm' must be true or false", EXIT_USAGE)
        planning.refuse_if_revising(ctx.store.root, change)  # its designer is still editing it
        return design.approve(change, ctx.changes_dir, f"approve {change} (board)", "board",
                              ctx.main_checkout, ctx.store, confirm)
    if route == REJECT_DESIGN:  # final; the reason is the person's own words, typed in the dialog
        return _reject_design(body, ctx)
    if route == REQUEST_CHANGES:  # the person's text to the designer, before approving: not an approval
        return _request_changes(body, ctx)
    if route == SET_GROUP:
        return planning.set_group(_text(body, "change"), _optional(body, "group"), ctx)
    if route == TODO_TASK:
        remove = body.get("remove", False)
        if not isinstance(remove, bool):
            raise FactoryError("usage_error", "'remove' must be true or false", EXIT_USAGE)
        return planning.set_todo(design.full_id(_text(body, "task")), remove, ctx)
    if route == LAUNCH_TASK:  # what /factory-build does from the main checkout: claim, then launch
        task_id = design.full_id(_text(body, "task"))
        agent, reviewer = _agent(body, "agent"), _agent(body, "reviewer")
        tasks.launch_choices(agent, reviewer, ctx)  # a bad choice claims nothing
        _, warnings = tasks.claim(task_id, ctx)
        try:
            data, more = tasks.launch(task_id, agent, reviewer, ctx)
        except FactoryError as exc:
            _unless_unconfirmed(exc, f"{task_id} was claimed but its lead agent did not start: {exc.message}. "
                                     f"Launch it with /factory-build {task_id} or recover it with /factory-status")
            raise
        return data, warnings + more
    if route == DISMISS_START:
        _dismiss_start(ctx.store.root, design.full_id(_text(body, "task")))
        return {"task": design.full_id(_text(body, "task"))}, []
    if route == DISMISS_MERGE_WARNINGS:
        task_id = design.full_id(_text(body, "task"))
        if ctx.store.read_task(task_id) is not None:
            ctx.store.update_task(task_id, lambda s: {k: v for k, v in s.items() if k != "merge_warnings"},
                                  "dismiss_merge_warnings")
        return {"task": task_id}, []
    if route == REWORK_TASK:  # back to In progress with the person's feedback, and a new lead on it
        task_id = design.full_id(_text(body, "task"))
        feedback = _optional(body, "feedback", limit=4000) or ""
        record = ctx.store.read_task(task_id)
        previous = tasks.last_attempt(record)
        agent, explicit_reviewer = _agent(body, "agent") or previous.get("agent"), _agent(body, "reviewer")
        # a bad choice must fail before the task moves back to In progress
        tasks.launch_choices(agent, explicit_reviewer, ctx, previous=previous)
        data, warnings = tasks.rework(task_id, feedback, ctx)
        try:
            launched, more = tasks.launch(task_id, agent, explicit_reviewer, ctx)
        except FactoryError as exc:
            _unless_unconfirmed(exc, f"changes were requested on {task_id} but its lead agent did not start: "
                                     f"{exc.message}. Launch it with /factory-build {task_id}")
            raise
        return {**data, "launch": launched}, warnings + more
    if route == RESUME_TASK:
        relaunch = body.get("relaunch", False)
        if not isinstance(relaunch, bool):
            raise FactoryError("usage_error", "'relaunch' must be true or false", EXIT_USAGE)
        return task_resume.resume(design.full_id(_text(body, "task")), ctx, relaunch)
    if route == UNBLOCK_TASK:  # `task unblock`; with `preview`, only what it would do
        task_id = design.full_id(_text(body, "task"))
        if _flag(body, "preview"):
            return tasks.unblock_preview(task_id, ctx), []
        return tasks.unblock(task_id, ctx)
    if route == CLEANUP_TASK:  # `task cleanup`, never ignoring a failed hook; `preview`: only what it would remove
        task_id = design.full_id(_text(body, "task"))
        if _flag(body, "preview"):
            return tasks.cleanup_preview(task_id, ctx), []
        return tasks.cleanup(task_id, ctx, _flag(body, "keep"))
    if route == RECOVER_TASK:
        return _recover_task(body, ctx)
    if route == APPROVE_CATEGORY:
        task_id = design.full_id(_text(body, "task"))
        return tasks.approve_category(task_id, _text(body, "category"), _text(body, "note"), ctx)
    if route == FOCUS_TERMINAL:
        return _focus_terminal(body, ctx)
    if route == STOP_RUN:
        return _stop_run(body, ctx)
    if route == REPLY_RUN:
        return _reply_run(body, ctx)
    if route == NOTE_TASK:
        return _note_task(body, ctx)
    if route == OPEN_RUN:
        return tasks.open_run(_text(body, "run"), ctx)
    if route == CHECK_MERGE:  # asks GitHub at once; only its answer moves the task
        return _check_merge(ctx, design.full_id(_text(body, "task")))
    if route == PUBLISH_TASK:
        return tasks.publish(design.full_id(_text(body, "task")), ctx)
    if route == ADD_IDEA:
        return planning.add_idea(ctx.store.root, _text(body, "text"), _optional(body, "title"))
    if route == EDIT_IDEA:
        text = body.get("text")
        title = body.get("title")
        if text is not None and not isinstance(text, str):
            raise FactoryError("usage_error", "'text' must be a text", EXIT_USAGE)
        if title is not None and not isinstance(title, str):
            raise FactoryError("usage_error", "'title' must be a text", EXIT_USAGE)
        return planning.edit_idea(ctx.store.root, _text(body, "idea"), text=text, title=title)
    if route == DROP_IDEA:
        return planning.drop_idea(ctx.store.root, _text(body, "idea"))
    if route == DESIGN_IDEA:
        return planning.design_idea(_text(body, "idea"), _agent(body, "agent"), ctx)
    raise FactoryError("action_unknown", f"no board action {route}", EXIT_USAGE)


def _flag(body: dict[str, Any], field: str) -> bool:
    value = body.get(field, False)
    if not isinstance(value, bool):
        raise FactoryError("usage_error", f"'{field}' must be true or false", EXIT_USAGE)
    return value


def _recover_task(body: dict[str, Any], ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """`task recover` (a preview of it, or `--confirm` with `replace` when the person says the previous
    agent is abandoned), then a new lead launched in the same workspace, as the CLI's next step says.
    `task recover` has no instructions option, so none is taken here."""
    task_id = design.full_id(_text(body, "task"))
    agent = _agent(body, "agent")
    if _flag(body, "preview"):
        return tasks.recover_preview(task_id, ctx, agent=agent), []
    replace = _flag(body, "replace")
    record = ctx.store.read_task(task_id)
    previous = tasks.last_attempt(record)
    agent, explicit_reviewer = agent or previous.get("agent"), _agent(body, "reviewer")
    if record is not None:  # a bad choice must fail before the task is recovered
        tasks.launch_choices(agent, explicit_reviewer, ctx, previous=previous)
    data, warnings = tasks.recover(task_id, True, ctx, replace)
    try:
        launched, more = tasks.launch(task_id, agent, explicit_reviewer, ctx)
    except FactoryError as exc:
        _unless_unconfirmed(exc, f"{task_id} was recovered but its lead agent did not start: {exc.message}. "
                                 f"Launch it with /factory-build {task_id}")
        raise
    return {**data, "launch": launched}, warnings + more


def _reject_design(body: dict[str, Any], ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Reject a design with the reason typed on the board (as `design reject`, recorded as `board`),
    then stop its designer if it is still running."""
    change = design.full_id(_text(body, "change"))
    if not design_model.CHANGE_ID.match(change):
        raise FactoryError("usage_error", f"'{change}' is not a change id (CHG-N)", EXIT_USAGE)
    reason = _text(body, "reason")
    data, warnings = design.reject(change, ctx.changes_dir, reason, ctx.main_checkout, ctx.store.root, "board")
    try:
        found = planning.read(ctx.store.root).get("designers")
    except FactoryError:  # the rejection is done; with no planning file there is no designer to stop
        found = None
    holder = found.get(change) if isinstance(found, dict) else None
    run = holder.get("run") if isinstance(holder, dict) else None
    stopped = False
    if isinstance(run, str) and run:
        stopped = launcher.stop(ctx.store.root, run)
        if not stopped:
            warnings.append(f"{change} was rejected but its designer ({run}) could not be stopped: close its terminal")
    return {**data, "designer_stopped": stopped}, warnings


def _unless_unconfirmed(exc: FactoryError, message: str) -> None:
    """A failed launch says what happened, except `launch_unconfirmed`, which says itself: check
    Orca, never launch again."""
    if exc.code != "launch_unconfirmed":
        exc.message = message


def _focus_terminal(body: dict[str, Any], ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Bring a run's terminal (or that of a task's lead, or of an idea's designer) to the front, where the person
    answers the agent in its own conversation. The terminal is the one the run was opened in; a record
    from before runs has its handle."""
    if body.get("run") is not None:
        subject = _text(body, "run")
        holder = {"run": subject}
    elif body.get("idea") is not None:
        idea_id = _text(body, "idea")
        idea = next((i for i in planning.read(ctx.store.root).get("ideas") or []
                     if str(i.get("id")).lower() == idea_id.lower()), None)
        holder = (idea or {}).get("designing") or {}
        subject = idea_id
    else:
        subject = design.full_id(_text(body, "task"))
        holder = tasks.last_attempt(ctx.store.read_task(subject))
    run = runs.read(ctx.store.root, str(holder["run"])) if holder.get("run") else None
    handle = runs.terminal_ref(ctx.store.root, holder.get("run")) or holder.get("terminal")
    opener = ((run or {}).get("terminal") or {}).get("opener")
    if not handle and opener != "manual":
        raise FactoryError("terminal_unknown", f"no agent terminal is known for {subject}", EXIT_PRECONDITION)
    focused, message = spawn.focus(run, str(handle) if handle else None)
    shown = {"terminal": handle, "focused": focused, "opener": opener or "orca", "message": message}
    if opener == "manual" and run:
        shown["command"] = spawn.command_for(run)
    return shown, []


def _stop_run(body: dict[str, Any], ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Stop one supervised run's agent; refuse if it is still alive afterwards."""
    run_id = _text(body, "run")
    if runs.read(ctx.store.root, run_id) is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION)
    if not launcher.stop(ctx.store.root, run_id):
        raise FactoryError("terminal_still_open",
                           f"{run_id} could not be stopped: close its terminal", EXIT_PRECONDITION)
    return {"run": run_id, "stopped": True}, []


def _reply_run(body: dict[str, Any], ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """The person's text to the agent of a run (a lead or designer that asks or is idle). The text goes on to the
    launcher as it came and is never in the answer or in an error; a refusal says why and nothing was sent."""
    run_id = _text(body, "run")
    text = body.get("text")
    if not isinstance(text, str):
        raise FactoryError("usage_error", "'text' is required", EXIT_USAGE)
    if body.get("kind", "answer") != "answer":
        raise FactoryError("usage_error", "the board only sends answers for now", EXIT_USAGE)
    expect = body.get("expect")
    event_at = expect.get("event_at") if isinstance(expect, dict) else None
    if event_at is not None and not isinstance(event_at, str):
        raise FactoryError("usage_error", "'expect.event_at' must be a text", EXIT_USAGE)
    sent = replies.send(ctx.store.root, lambda: ctx, run_id, text, "answer", "board", event_at)
    return {k: sent[k] for k in ("run", "mode", "new_run", "command") if k in sent}, []


def _note_task(body: dict[str, Any], ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """The person's note for a task's working lead, which reads it at its next checkpoint (the same code as
    `swfactory task note`, never a pause). Neither the text nor a masked copy comes back, nor is in an error."""
    task_id = design.full_id(_text(body, "task"))
    text = body.get("text")
    if not isinstance(text, str):
        raise FactoryError("usage_error", "'text' is required", EXIT_USAGE)
    problem = launcher.check_text(text)
    if problem:
        raise FactoryError("usage_error", problem, EXIT_USAGE)
    tasks.note(task_id, text.strip(), False, ctx)
    return {"task": task_id, "saved": True}, []


def _request_changes(body: dict[str, Any], ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Ask the designer of a design waiting for approval to change it. The text goes on as it came and is never in
    the answer or in an error."""
    text = body.get("text")
    if not isinstance(text, str):
        raise FactoryError("usage_error", "'text' is required", EXIT_USAGE)
    fresh = body.get("fresh", False)
    if not isinstance(fresh, bool):
        raise FactoryError("usage_error", "'fresh' must be true or false", EXIT_USAGE)
    expect = body.get("expect")
    event_at = expect.get("event_at") if isinstance(expect, dict) else None
    if event_at is not None and not isinstance(event_at, str):
        raise FactoryError("usage_error", "'expect.event_at' must be a text", EXIT_USAGE)
    sent, warnings = planning.request_changes(_text(body, "change"), text, fresh, ctx, event_at)
    return {k: sent[k] for k in ("change", "run", "mode", "new_run", "command") if k in sent}, warnings


def _text(body: dict[str, Any], field: str) -> str:
    value = _optional(body, field)
    if value is None:
        raise FactoryError("usage_error", f"'{field}' is required", EXIT_USAGE)
    return value


def _optional(body: dict[str, Any], field: str, limit: int = 2000) -> str | None:
    value = body.get(field)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise FactoryError("usage_error", f"'{field}' must be a text of at most {limit} characters", EXIT_USAGE)
    return value.strip()


def _agent(body: dict[str, Any], field: str) -> str | None:
    value = _optional(body, field)
    if value is not None and value not in config.AGENT_NAMES:
        names = " or ".join(config.AGENT_NAMES)
        raise FactoryError("usage_error", f"'{field}' must be {names}, not '{value}'", EXIT_USAGE)
    return value


def _http_status(error: FactoryError) -> int:
    if error.code.endswith("_not_found"):
        return 404
    return {EXIT_USAGE: 400, EXIT_PRECONDITION: 409, EXIT_CONFLICT: 409, EXIT_UNAVAILABLE: 503}.get(
        error.exit_code, 500)


# --- The server -----------------------------------------------------------------------------------


UNSHOWN = {"generated_at", "minutes_since_checkpoint", "last_activity", "active"}  # the page never prints them


def _without(value: Any, keys: set[str]) -> Any:
    """`value` without those keys at any depth: what the ETag is made of, so a clock or a terminal
    write alone does not make the page download and parse the board again."""
    if isinstance(value, dict):
        return {k: _without(v, keys) for k, v in value.items() if k not in keys}
    return [_without(v, keys) for v in value] if isinstance(value, list) else value


class UsageCache:
    """Background stale-while-revalidate cache for `agy usage --json`: never blocks snapshots and
    backs off to `backoff` seconds when `agy` is missing or fails."""

    def __init__(self, fetcher: Callable[[], dict[str, Any] | None], interval: float = USAGE_SECONDS,
                 backoff: float = USAGE_BACKOFF_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._fetcher = fetcher
        self._interval, self._backoff, self._clock = interval, backoff, clock
        self._lock = threading.Lock()
        self._value: dict[str, Any] | None = None
        self._next_at = float("-inf")
        self._running = False
        self._thread: threading.Thread | None = None

    def get(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._running and self._clock() >= self._next_at:
                self._running = True
                self._thread = threading.Thread(target=self._refresh, daemon=True)
                self._thread.start()
            return self._value

    def close(self) -> None:
        thread = self._thread
        if thread:
            thread.join(timeout=10)

    def _refresh(self) -> None:
        try:
            result = self._fetcher()
        except Exception:
            result = None
        with self._lock:
            if result is not None:
                self._value = result
                self._next_at = self._clock() + self._interval
            else:
                self._next_at = self._clock() + self._backoff
            self._running = False


class Snapshot:
    """The last board computed, served at once and recomputed behind a request when it is old: one
    computation at a time, and none without a request. Only the first request, and the one after an
    action (`invalidate`), wait for one."""

    def __init__(self, compute: Callable[[bool], dict[str, Any]], interval: float = CACHE_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._compute = compute  # its argument: whether the periodic jobs may run too
        self._interval, self._clock = interval, clock
        self._done = threading.Condition()
        self._data: dict[str, Any] | None = None
        self._body, self._etag, self._at = b"", "", 0.0
        self._wanted, self._built = 0, 0  # actions so far, and how many the body has seen
        self._running = False
        self._thread: threading.Thread | None = None

    def get(self) -> tuple[bytes, str]:
        """(JSON body, its ETag). Raises only while there is no board at all."""
        with self._done:
            while self._data is None or self._built < self._wanted:
                if self._running:
                    self._done.wait()
                elif self._data is None:
                    self._first()
                else:
                    self._start()
            if not self._running and self._clock() - self._at > self._interval:
                self._start()
            return self._body, self._etag

    def invalidate(self) -> None:
        with self._done:
            self._wanted += 1

    def close(self) -> None:
        if self._thread:
            self._thread.join(timeout=10)

    def _first(self) -> None:
        self._running, seen = True, self._wanted
        self._done.release()
        try:
            data = self._compute(False)
        except BaseException:
            self._done.acquire()
            self._running = False
            self._done.notify_all()
            raise
        self._done.acquire()
        self._store(data, data, seen)

    def _start(self) -> None:
        self._running = True
        self._thread = threading.Thread(target=self._refresh, args=(self._wanted,), daemon=True)
        self._thread.start()

    def _refresh(self, seen: int) -> None:
        try:
            try:
                data = self._compute(True)
                shown = data
            except Exception as exc:  # keep the last good board and say why it is old
                data = self._data or {}
                shown = {**data, "refresh_error": mask_secrets(f"{type(exc).__name__}: {exc}")}
            with self._done:
                self._store(data, shown, seen)
        finally:  # whatever happened, `get()` must not wait for a refresh that is gone
            with self._done:
                if self._running:
                    self._running, self._built = False, seen  # the old board stays; no retry loop
                    self._done.notify_all()

    def _store(self, data: dict[str, Any], shown: dict[str, Any], seen: int) -> None:
        """Called holding the condition."""
        stable = json.dumps(_without(shown, UNSHOWN))
        self._data, self._body = data, json.dumps(shown).encode("utf-8")
        self._etag = f'"{hashlib.sha256(stable.encode("utf-8")).hexdigest()[:32]}"'
        self._at, self._built, self._running = self._clock(), seen, False
        self._done.notify_all()


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        # HTTPServer looks up the host's name (socket.getfqdn), which can hang for a long time on
        # macOS; the board only listens on 127.0.0.1 and never needs that name.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


def serve(main_checkout: Path, state_dir: Path, port: int, idle_minutes: float, home: Path) -> None:
    """Serve the board in the foreground until stopped (`POST /stop` with the token in
    `board.json`, Ctrl-C or SIGTERM) or idle for `idle_minutes`."""
    other = running(main_checkout, state_dir)
    if other:
        raise FactoryError("board_running", f"a board is already running at {other['url']}", EXIT_CONFLICT)
    last_seen = [time.monotonic()]
    token = secrets.token_urlsafe(24)
    # The page's own token for its actions: only in the page this process serves (read same-origin
    # only, thanks to the Host check), never in board.json, a snapshot or the CLI's answers.
    action_token = secrets.token_urlsafe(24)
    acting = threading.Lock()
    stopping = threading.Event()
    usage: dict[str, Any] = {"at": 0.0, "accounts": None, "base": None, "as_of": None}
    agy_cache = UsageCache(_fetch_antigravity_usage)
    merges_at = [float("-inf")]

    def compute(jobs: bool) -> dict[str, Any]:
        ctx = tasks.Context(main_checkout, TaskStore(state_dir))  # fresh: Orca may have recovered
        if jobs and time.monotonic() - merges_at[0] > MERGES_SECONDS:
            # Recording a merge is a fact, not a decision: the one change the board makes on its
            # own (the person's clicks go through `act`).
            sync.fetch(main_checkout, state_dir, force=False)
            tasks.record_merges(ctx)
            tasks.record_deploys(ctx)  # also only observed facts: the repo's read-only checks
            merges_at[0] = time.monotonic()
        if jobs:
            _watch_merges(ctx)  # a merge on GitHub is noticed within seconds, only for tasks ready to merge
        if usage["accounts"] is None or time.monotonic() - usage["at"] > USAGE_SECONDS:
            usage.update(at=time.monotonic(), accounts=ctx.accounts(), base=ctx.base(), as_of=now())
        ctx.use_accounts(usage["accounts"])
        if usage["base"]:  # asked to Orca once a minute, with the usage; a failure is asked again at once
            ctx.use_base(usage["base"])
        orca_agy = (usage["accounts"] or {}).get("antigravity") or {}
        agy_usage = None if (orca_agy.get("session") or orca_agy.get("weekly")) else agy_cache.get()
        return collect(ctx, home, antigravity_usage=agy_usage, fetch_antigravity=False, orca_at=usage["as_of"])

    snapshot_cache = Snapshot(compute)

    class Handler(BaseHTTPRequestHandler):
        timeout = 30  # an idle connection must not hold a thread forever

        def _allowed(self) -> bool:
            bound = self.server.server_port  # type: ignore[attr-defined]
            if self.headers.get("Host") in (f"127.0.0.1:{bound}", f"localhost:{bound}"):
                return True
            self._drain()
            self._send(403, "text/plain", b"forbidden")  # another site through DNS rebinding
            return False

        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            if not self._allowed():
                return
            path = self.path.split("?", 1)[0]
            if path == "/health":
                health = {"factory_board": True, "pid": os.getpid(), "repo": str(main_checkout)}
                return self._send(200, "application/json", json.dumps(health).encode("utf-8"))
            last_seen[0] = time.monotonic()
            if path == "/":
                return self._send(200, "text/html; charset=utf-8", page(token=action_token).encode("utf-8"))
            if path == "/api/board":
                try:
                    body, etag = snapshot_cache.get()
                    headers = {"Cache-Control": "no-cache", "ETag": etag}
                    if self.headers.get("If-None-Match") == etag:
                        return self._send(304, "application/json", b"", headers)
                    return self._send(200, "application/json", body, headers)
                except Exception as exc:  # the page shows it and keeps polling
                    error = {"error": mask_secrets(f"{type(exc).__name__}: {exc}")}
                    return self._send(500, "application/json", json.dumps(error).encode("utf-8"))
            if path == "/api/design":
                change = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("change") or [""])[0]
                try:
                    found = design_text(tasks.Context(main_checkout, TaskStore(state_dir)), change)
                except FactoryError as exc:
                    refused = mask_secrets(json.dumps({"error": exc.message})).encode("utf-8")
                    return self._send(_http_status(exc), "application/json", refused)
                return self._send(200, "application/json", json.dumps(found).encode("utf-8"))
            if path == "/api/conversation":
                if not self._valid_token(action_token):
                    return self._send(403, "text/plain", b"forbidden")
                run_id = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("run") or [""])[0]
                try:
                    found = run_conversation(state_dir, run_id)
                except FactoryError as exc:
                    refused = mask_secrets(json.dumps({"code": exc.code, "error": exc.message})).encode("utf-8")
                    return self._send(_http_status(exc), "application/json", refused)
                return self._send(200, "application/json", json.dumps(found).encode("utf-8"))
            if path == "/api/tokens":
                if not self._valid_token(action_token):
                    return self._send(403, "text/plain", b"forbidden")
                task_id = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("task") or [""])[0]
                try:
                    found = task_tokens(state_dir, task_id)
                except FactoryError as exc:
                    refused = mask_secrets(json.dumps({"code": exc.code, "error": exc.message})).encode("utf-8")
                    return self._send(_http_status(exc), "application/json", refused)
                return self._send(200, "application/json", json.dumps(found).encode("utf-8"))
            if path == "/api/timeline":
                if not self._valid_token(action_token):
                    return self._send(403, "text/plain", b"forbidden")
                task_id = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("task") or [""])[0]
                try:
                    found = task_timeline(state_dir, task_id)
                except FactoryError as exc:
                    refused = mask_secrets(json.dumps({"code": exc.code, "error": exc.message})).encode("utf-8")
                    return self._send(_http_status(exc), "application/json", refused)
                return self._send(200, "application/json", json.dumps(found).encode("utf-8"))
            self._send(404, "text/plain", b"not found")

        def _valid_token(self, expected: str | None) -> bool:
            sent = self.headers.get(TOKEN_HEADER, "")
            return expected is not None and sent.isascii() and secrets.compare_digest(sent, expected)

        def _drain(self) -> None:
            """Read a refused request's body first: answering without reading it makes some
            systems (Windows) reset the connection before the client reads the answer."""
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return
            if 0 < length <= MAX_BODY:
                self.rfile.read(length)

        def do_POST(self) -> None:  # noqa: N802 (http.server API)
            if not self._allowed():
                return
            # `/stop` takes the token in board.json (the CLI's); the page's actions take the action
            # token embedded in the live page. Neither one opens the other's door.
            expected = token if self.path == "/stop" else action_token if self.path in ACTIONS else None
            if not self._valid_token(expected):
                self._drain()
                return self._send(403, "text/plain", b"forbidden")
            if self.path in ACTIONS:
                return self._action()
            try:
                self._send(200, "application/json", b'{"stopping": true}')
            finally:
                # An authenticated stop remains valid if the client disconnects mid-response.
                stopping.set()

        def _action(self) -> None:
            bound = self.server.server_port  # type: ignore[attr-defined]
            origin = self.headers.get("Origin")
            if origin is not None and origin not in (f"http://127.0.0.1:{bound}", f"http://localhost:{bound}"):
                self._drain()
                return self._send(403, "text/plain", b"forbidden")
            last_seen[0] = time.monotonic()
            starting: str | None = None
            failure: FactoryError | None = None
            try:
                body = self._json_body()
                if self.path == LAUNCH_TASK:  # the card moves now, and a second Start is refused
                    starting = begin_start(state_dir, body, tasks.Context(main_checkout, TaskStore(state_dir)))
                    snapshot_cache.invalidate()
                # One action at a time: each reads state, then changes it. A reply waits for the launcher
                # (up to its grace) and the launcher already takes one reply at a time, so it holds nobody.
                with contextlib.nullcontext() if self.path in (REPLY_RUN, REQUEST_CHANGES) else acting:
                    data, warnings = act(self.path, body, tasks.Context(main_checkout, TaskStore(state_dir)))
                status, envelope = 200, ok_envelope(data, warnings)
            except FactoryError as exc:
                status, envelope, failure = _http_status(exc), error_envelope(exc), exc
            except Exception as exc:  # noqa: BLE001 - still answer with the contract
                failure = FactoryError("unexpected_error", f"{type(exc).__name__}: {exc}", EXIT_ERROR)
                status, envelope = 500, error_envelope(failure)
            if starting:
                end_start(state_dir, starting, failure)
            snapshot_cache.invalidate()  # the next poll shows what the action changed
            self._send(status, "application/json", mask_secrets(json.dumps(envelope)).encode("utf-8"))

        def _json_body(self) -> dict[str, Any]:
            if self.headers.get_content_type() != "application/json":
                raise FactoryError("usage_error", "send the action as application/json", EXIT_USAGE)
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                raise FactoryError("usage_error", "Content-Length is required", EXIT_USAGE) from None
            if not 0 <= length <= MAX_BODY:
                raise FactoryError("usage_error", f"the action body must be at most {MAX_BODY} bytes", EXIT_USAGE)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                raise FactoryError("usage_error", "the action body is not JSON", EXIT_USAGE) from None
            if not isinstance(body, dict):
                raise FactoryError("usage_error", "the action body must be a JSON object", EXIT_USAGE)
            return body

        def _send(self, status: int, kind: str, body: bytes, headers: dict[str, str] | None = None) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
                for name, value in (headers or {"Cache-Control": "no-store"}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True  # the client went away: nobody to answer, nothing to report

        def log_message(self, format: str, *args: Any) -> None:
            pass

    try:
        server = _Server(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise FactoryError("board_port_busy", f"cannot listen on 127.0.0.1:{port}: {exc}", EXIT_UNAVAILABLE) from exc
    bound = server.server_address[1]
    info_path = state_dir / INFO_FILE
    info = {"pid": os.getpid(), "port": bound, "url": f"http://127.0.0.1:{bound}/", "started_at": now(),
            "repo": str(main_checkout), "token": token, "launch": os.environ.get(LAUNCH_VARIABLE)}
    pending = state_dir / f".{INFO_FILE}.{os.getpid()}.tmp"  # readers never see a half-written file
    pending.write_text(json.dumps(info) + "\n", encoding="utf-8")
    system.replace(pending, info_path)

    def watch() -> None:
        while not stopping.wait(IDLE_CHECK_SECONDS):
            if time.monotonic() - last_seen[0] > idle_minutes * 60:
                stopping.set()
        server.shutdown()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    threading.Thread(target=watch, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        server.server_close()
        snapshot_cache.close()
        if _read_info(state_dir).get("token") == token:
            info_path.unlink(missing_ok=True)


# --- Background process: start, status, stop, open ------------------------------------------------
# The board is told apart from any other process by HTTP (its /health names this repository and
# its pid), never by inspecting process ids: on Windows a "probe" signal would kill the process.


def _read_info(state_dir: Path) -> dict[str, Any]:
    try:
        info = json.loads((state_dir / INFO_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def _health(info: dict[str, Any]) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(info['port'])}/health", timeout=2) as reply:
            health = json.loads(reply.read())
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):  # also one dying mid-answer
        return None
    return health if isinstance(health, dict) and health.get("factory_board") else None


def running(main_checkout: Path, state_dir: Path) -> dict[str, Any] | None:
    """The board serving this repository and answering, or None. An info file nobody answers for
    (checked twice, in case the board is just busy) is removed."""
    info = _read_info(state_dir)
    if not info:
        return None
    for _ in range(2):
        health = _health(info)
        if health and health.get("pid") == info.get("pid") and health.get("repo") == str(main_checkout):
            return info
    (state_dir / INFO_FILE).unlink(missing_ok=True)
    return None


def _free_port(preferred: int) -> int:
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            return 0  # the server picks a free one


def start(main_checkout: Path, state_dir: Path, port: int | None) -> dict[str, Any]:
    """Start the board in the background, or return the one already running."""
    with system.exclusive_lock(state_dir / LOCK_FILE):  # two quick `board open` never launch two
        current = running(main_checkout, state_dir)
        if current:
            return {**_public(current), "running": True, "started": False}
        cfg = config.load_config(main_checkout / ".factory" / "config.toml")
        chosen = _free_port(port or cfg["board"]["port"])
        launch = secrets.token_hex(8)
        with (state_dir / LOG_FILE).open("a", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "swfactory", "board", "serve", "--port", str(chosen)],
                cwd=main_checkout, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                env={**os.environ, LAUNCH_VARIABLE: launch}, **system.detached(),
            )
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline and process.poll() is None:
            info = _read_info(state_dir)
            if info.get("launch") == launch and _health(info):
                return {**_public(info), "running": True, "started": True}
            time.sleep(0.1)
        if process.poll() is None:
            process.terminate()
    raise FactoryError("board_not_started", f"the board did not start; see {state_dir / LOG_FILE}", EXIT_ERROR)


def _public(info: dict[str, Any]) -> dict[str, Any]:
    """The info file without its token (the token only stops the board)."""
    return {k: v for k, v in info.items() if k not in ("token", "launch")}


def status(main_checkout: Path, state_dir: Path) -> dict[str, Any]:
    current = running(main_checkout, state_dir)
    return {**_public(current), "running": True} if current else {"running": False}


def stop(main_checkout: Path, state_dir: Path) -> dict[str, Any]:
    """Ask this repository's board to stop, with the token only it and this user can read."""
    current = running(main_checkout, state_dir)
    if not current:
        return {"running": False, "stopped": False}
    request = urllib.request.Request(f"http://127.0.0.1:{int(current['port'])}/stop", data=b"", method="POST",
                                     headers={TOKEN_HEADER: str(current.get("token", ""))})
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            reply.read()  # let the server finish its response before closing the connection
    except OSError as exc:
        raise FactoryError("board_not_stopped", f"the board did not accept the stop: {exc}", EXIT_ERROR) from exc
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _health(current):
        time.sleep(0.1)
    if _health(current):
        raise FactoryError("board_not_stopped", "the board is still answering; try again", EXIT_ERROR)
    (state_dir / INFO_FILE).unlink(missing_ok=True)
    return {"running": False, "stopped": True, "pid": current["pid"]}


def open_board(main_checkout: Path, state_dir: Path, port: int | None) -> tuple[dict[str, Any], list[str]]:
    """Start the board if needed and open it in an Orca browser tab when Orca is running, else (with no
    warning: Orca is optional) in the system browser."""
    info = start(main_checkout, state_dir, port)
    warnings: list[str] = []
    opened: str | None = None
    if orca.ready():
        try:
            orca.run(["tab", "create", "--url", info["url"], "--worktree", f"path:{main_checkout}"])
            opened = "orca"
        except FactoryError as exc:
            warnings.append(f"could not open an Orca tab ({exc.message}); opening the system browser")
    if opened is None:
        opened = "browser" if webbrowser.open(info["url"]) else None
    return {**info, "opened_in": opened}, warnings
