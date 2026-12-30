"""What a task has cost in tokens, from the sessions on disk its run records point to.

Each run of the task (`store/runs.py`) has a `role` and a `transcript_path`; a Claude run's subagents are the
`subagents/*.jsonl` files beside its transcript. Tokens are counted per role (`lead`, `helpers` = the
lead's subagents, `reviewers`) and by kind (`new` input, `cached` read, `written` to the cache, `output`).
A session that cannot be read, or that has no token counts, is reported as unknown with a short reason,
never as zero. No prices. The counts of a file are cached by (size, mtime) for the life of the process.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.core.output import FactoryError
from swfactory.store import runs

KINDS = ("new", "cached", "written", "output")
ROLES = ("lead", "helpers", "reviewers")
CACHE_LIMIT = 512

_cache: dict[tuple[str, str], tuple[tuple[int, int], dict[str, int] | None]] = {}
_lock = threading.Lock()


def file_tokens(provider: str, path: Path) -> dict[str, int] | None:
    """The tokens of one session file by kind, None when it cannot be read or has no token counts. Cached
    until the file's size or modification time changes, so reopening a task does not read it again."""
    adapter = agent_providers.find(provider)
    if adapter is None:
        return None
    try:
        info = path.stat()
        stamp = (info.st_size, info.st_mtime_ns)
        key = (provider, str(path))
        with _lock:
            hit = _cache.get(key)
        if hit and hit[0] == stamp:
            return hit[1]
        counted = adapter.tokens(path)
    except OSError:
        return None
    result = {k: int(v) for k, v in counted.items()} if counted else None
    with _lock:
        if len(_cache) >= CACHE_LIMIT:
            _cache.clear()
        _cache[key] = (stamp, result)
    return result


def session_tokens(provider: str, transcript: object) -> dict[str, int] | None:
    """The tokens of a run's session file (its `transcript_path`), or None; never raises."""
    if not isinstance(transcript, str) or not transcript.strip():
        return None
    try:
        return file_tokens(provider, Path(transcript))
    except (OSError, FactoryError):
        return None


def for_task(state_dir: Path, task_id: str) -> dict[str, Any]:
    """The task's tokens: `roles` (each with `tokens` by kind, None when no session could be read,
    `sessions` read, and one `unknown` reason per session that could not be) and the `total` over the roles."""
    totals: dict[str, dict[str, int]] = {role: {} for role in ROLES}
    sessions = dict.fromkeys(ROLES, 0)
    unknown: dict[str, list[str]] = {role: [] for role in ROLES}
    counted: set[tuple[str, str]] = set()

    def add(role: str, provider: str, path: Path, fallback: dict[str, int] | None = None) -> None:
        if (role, str(path)) in counted:  # a resumed lead is another run of the same session
            return
        counted.add((role, str(path)))
        found = file_tokens(provider, path)
        if found is None and isinstance(fallback, dict) and fallback:
            found = {kind: int(fallback[kind]) for kind in KINDS if kind in fallback} or None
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
        add(role, provider, path, fallback=run.get("tokens"))
        adapter = agent_providers.find(provider)
        if adapter is not None:
            files, lost = adapter.helper_files(run, path)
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
