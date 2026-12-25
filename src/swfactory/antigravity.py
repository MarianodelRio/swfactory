"""Antigravity (`agy`) integration: usage parsing and launch-settings re-exports."""

from __future__ import annotations

from typing import Any

from swfactory.adapters.agents.antigravity import (
    HOOK_EVENTS,
    SETTINGS_SUBPATH,
    hooks_dir,
    hooks_file,
    hooks_payload,
    launch_settings,
    title_command,
    user_title_command,
    write_hooks,
)
from swfactory.adapters.agents.base import HOOK_TIMEOUT

__all__ = [
    "HOOK_EVENTS",
    "HOOK_TIMEOUT",
    "SETTINGS_SUBPATH",
    "hooks_dir",
    "hooks_file",
    "hooks_payload",
    "launch_settings",
    "title_command",
    "usage_windows",
    "user_title_command",
    "write_hooks",
]


def usage_windows(data: Any) -> dict[str, dict[str, Any] | None]:
    """Extract `{session, weekly}` for the Gemini group from `agy usage --json`, tolerating missing fields."""
    empty: dict[str, dict[str, Any] | None] = {"session": None, "weekly": None}
    if not isinstance(data, dict):
        return empty
    command = data.get("command")
    if isinstance(command, dict):
        inner = command.get("data")
        groups = inner.get("groups") if isinstance(inner, dict) else None
    else:
        groups = data.get("groups")
    if not isinstance(groups, list):
        return empty
    gemini = next(
        (g for g in groups if isinstance(g, dict) and isinstance(g.get("name"), str) and "gemini" in g["name"].lower()),
        None,
    )
    if not isinstance(gemini, dict) or not isinstance(gemini.get("buckets"), list):
        return empty
    windows: dict[str, dict[str, Any] | None] = dict(empty)
    mapping = {"5h": "session", "weekly": "weekly"}
    for bucket in gemini["buckets"]:
        if not isinstance(bucket, dict):
            continue
        key = mapping.get(str(bucket.get("window") or ""))
        if not key:
            continue
        remaining = bucket.get("remaining_fraction")
        if not isinstance(remaining, (int, float)) or isinstance(remaining, bool):
            continue
        used_percent = max(0, min(100, round((1.0 - float(remaining)) * 100)))
        reset_time = bucket.get("reset_time")
        resets_at = reset_time.strip() if isinstance(reset_time, str) and reset_time.strip() else None
        windows[key] = {"used_percent": used_percent, "resets_at": resets_at}
    return windows
