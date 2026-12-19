"""What a task has cost in tokens, from the sessions on disk its run records point to.

Each run of the task (`runs.py`) has a `role` and a `transcript_path`; a Claude run's subagents are the
`subagents/*.jsonl` files beside its transcript. Tokens are counted per role (`lead`, `helpers` = the
lead's subagents, `reviewers`) and by kind (`new` input, `cached` read, `written` to the cache, `output`).
A session that cannot be read, or that has no token counts, is reported as unknown with a short reason,
never as zero. No prices. The counts of a file are cached by (size, mtime) for the life of the process.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from swfactory import runs
from swfactory.telemetry import BAD, TOKEN_FIELDS, jsonl

KINDS = ("new", "cached", "written", "output")
ROLES = ("lead", "helpers", "reviewers")
CLAUDE_USAGE = (("input_tokens", "input"), ("output_tokens", "output"),
                ("cache_read_input_tokens", "cache_read"), ("cache_creation_input_tokens", "cache_creation"))
ANTIGRAVITY_TOKENS = ("input_tokens", "cache_read_tokens", "output_tokens")
CACHE_LIMIT = 512

_cache: dict[tuple[str, str], tuple[tuple[int, int], dict[str, int] | None]] = {}
_lock = threading.Lock()


def number(value: Any) -> bool:
    """Whether `value` is a usable token count."""
    return type(value) in (int, float) and value >= 0


def add_message_usage(usage: dict[str, Any], previous: dict[str, float], into: dict[str, float]) -> None:
    """Add what a Claude message's `usage` says to `into`. A message is written more than once while it
    streams, each time with the totals so far: `previous` (one per message id) keeps what was added, so
    only the growth is."""
    for key, target in CLAUDE_USAGE:
        value = usage.get(key)
        if isinstance(value, int | float):
            delta = max(0, value - previous.get(target, 0))
            into[target] = into.get(target, 0) + delta
            previous[target] = max(value, previous.get(target, 0))


def _claude(path: Path) -> dict[str, float]:
    found: dict[str, float] = {}
    seen: dict[str, dict[str, float]] = {}
    for event in jsonl(path):
        message = event.get("message") if isinstance(event, dict) and event.get("type") == "assistant" else None
        usage = message.get("usage") if isinstance(message, dict) else None
        if isinstance(event, dict) and isinstance(message, dict) and isinstance(usage, dict):
            message_id = message.get("id") or event.get("uuid")
            add_message_usage(usage, seen.setdefault(str(message_id), {}) if message_id else {}, found)
    return {"new": found.get("input", 0), "cached": found.get("cache_read", 0),
            "written": found.get("cache_creation", 0), "output": found.get("output", 0)} if found else {}


def _codex(path: Path) -> dict[str, float]:
    """Codex's cumulative `token_count` events (the last one counts), or the sum of per-turn usages.
    Its input tokens include the cached ones."""
    latest: dict[str, float] = {}
    turns: dict[str, float] = {}
    for event in jsonl(path):
        payload = event.get("payload") if isinstance(event, dict) else None
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type") or event.get("type")
        info = payload.get("info")
        total = info.get("total_token_usage") if isinstance(info, dict) else None
        if kind == "token_count" and isinstance(total, dict):
            latest = {k: float(total[k]) for k in TOKEN_FIELDS if number(total.get(k))}
        elif kind == "turn.completed" and isinstance(payload.get("usage"), dict):
            for key in TOKEN_FIELDS:
                if number(payload["usage"].get(key)):
                    turns[key] = turns.get(key, 0) + payload["usage"][key]
    used = latest or turns
    if not used:
        return {}
    cached = used.get("cached_input_tokens", 0)
    return {"new": max(0, used.get("input_tokens", 0) - cached), "cached": cached,
            "written": used.get("cache_write_input_tokens", 0), "output": used.get("output_tokens", 0)}


def antigravity_usage(row: dict[str, Any], into: dict[str, float]) -> bool:
    """Add the tokens of one `PLANNER_RESPONSE` row to `into`; whether it had any."""
    had = False
    for key in ANTIGRAVITY_TOKENS:
        if number(row.get(key)):
            into[key] = into.get(key, 0) + row[key]
            had = True
    return had


def _antigravity(path: Path) -> dict[str, float]:
    found: dict[str, float] = {}
    for row in jsonl(path):
        if row is not BAD and isinstance(row, dict) and row.get("type") == "PLANNER_RESPONSE":
            antigravity_usage(row, found)
    return {"new": found.get("input_tokens", 0), "cached": found.get("cache_read_tokens", 0),
            "written": 0, "output": found.get("output_tokens", 0)} if found else {}


PARSERS = {"claude": _claude, "codex": _codex, "antigravity": _antigravity}


def file_tokens(provider: str, path: Path) -> dict[str, int] | None:
    """The tokens of one session file by kind, None when it cannot be read or has no token counts. Cached
    until the file's size or modification time changes, so reopening a task does not read it again."""
    parse = PARSERS.get(provider)
    if parse is None:
        return None
    try:
        info = path.stat()
        stamp = (info.st_size, info.st_mtime_ns)
        key = (provider, str(path))
        with _lock:
            hit = _cache.get(key)
        if hit and hit[0] == stamp:
            return hit[1]
        counted = parse(path)
    except OSError:
        return None
    result = {k: int(v) for k, v in counted.items()} if counted else None
    with _lock:
        if len(_cache) >= CACHE_LIMIT:
            _cache.clear()
        _cache[key] = (stamp, result)
    return result


def _helpers(run: runs.Run, path: Path) -> tuple[list[Path], list[str]]:
    """A Claude run's subagent session files, and the reasons for the recorded subagents without one."""
    folder = path.parent / path.stem / "subagents"
    files = sorted(folder.glob("*.jsonl")) if folder.is_dir() else []
    have = {p.stem.removeprefix("agent-") for p in files}
    found = run.get("subagents")
    recorded = found if isinstance(found, list) else []
    ids = [str(e["id"]).removeprefix("agent-") for e in recorded if isinstance(e, dict) and e.get("id")]
    lost = [i for i in ids if i not in have]
    return files, ["a helper's session was not found"] * len(lost)


def for_task(state_dir: Path, task_id: str) -> dict[str, Any]:
    """The task's tokens: `roles` (each with `tokens` by kind, None when no session could be read,
    `sessions` read, and one `unknown` reason per session that could not be) and the `total` over the roles."""
    totals: dict[str, dict[str, int]] = {role: {} for role in ROLES}
    sessions = dict.fromkeys(ROLES, 0)
    unknown: dict[str, list[str]] = {role: [] for role in ROLES}
    counted: set[tuple[str, str]] = set()

    def add(role: str, provider: str, path: Path) -> None:
        if (role, str(path)) in counted:  # a resumed lead is another run of the same session
            return
        counted.add((role, str(path)))
        found = file_tokens(provider, path)
        if found is None:
            unknown[role].append("session not found or without token counts")
            return
        sessions[role] += 1
        for kind in KINDS:
            totals[role][kind] = totals[role].get(kind, 0) + found.get(kind, 0)

    for run in runs.for_subject(state_dir, "task", task_id):
        role = {"lead": "lead", "reviewer": "reviewers"}.get(str(run.get("role")))
        provider, raw = str(run.get("provider")), run.get("transcript_path")
        if role is None:
            continue
        if not isinstance(raw, str) or not raw.strip():
            unknown[role].append("no session recorded")
            continue
        path = Path(raw)
        add(role, provider, path)
        if provider == "claude":
            files, lost = _helpers(run, path)
            helper_role = "helpers" if role == "lead" else role
            for file in files:
                add(helper_role, provider, file)
            unknown[helper_role].extend(lost)
    roles = {role: {"tokens": totals[role] or None, "sessions": sessions[role],
                    "unknown": unknown[role]} for role in ROLES}
    everything = {kind: sum(totals[role].get(kind, 0) for role in ROLES) for kind in KINDS}
    total = {"tokens": everything if any(totals.values()) else None, "sessions": sum(sessions.values()),
             "unknown": [reason for role in ROLES for reason in unknown[role]]}
    return {"task": task_id, "roles": roles, "total": total}
