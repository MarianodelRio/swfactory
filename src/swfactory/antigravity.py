"""Antigravity (`agy`) integration: launch-settings re-exports."""

from __future__ import annotations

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
    "user_title_command",
    "write_hooks",
]
