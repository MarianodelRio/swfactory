"""Codex provider adapter."""

from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path

from swfactory.adapters.agents.base import HOOK_TIMEOUT, AgentProvider, Mcp, Settings

CODEX_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PermissionRequest", "Stop", "SubagentStart",
                "SubagentStop", "Interrupt", "SessionEnd")


def _toml(value: object) -> str:
    """A TOML value for the Codex `-c` flag: strings, numbers, arrays and inline tables of those."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)  # a JSON string is a valid TOML basic string
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key} = {_toml(item)}" for key, item in value.items()) + "}"
    raise TypeError(f"no TOML form for {type(value).__name__}")


def _codex_hook(program: list[str], event: str, windows: bool) -> dict[str, object]:
    argv = [*program, "agent-event", event]
    # Codex runs `command` through `$SHELL -lc` (`/bin/sh`), and `commandWindows` through `%COMSPEC% /C`
    # (cmd.exe) on Windows; the argument list is quoted for each.
    hook: dict[str, object] = {"type": "command", "command": shlex.join(argv), "timeout": HOOK_TIMEOUT}
    if windows:
        hook["commandWindows"] = subprocess.list2cmdline(argv)
    return hook


class Codex(AgentProvider):
    """Codex (`codex`) provider."""

    name = "codex"
    label = "Codex"
    program = "codex"
    env_var = "SWFACTORY_CODEX"

    def _options(self, model: str | None, effort: str | None, settings: Settings) -> list[str]:
        options = ["-m", model] if model else []
        options += ["-c", f'model_reasoning_effort="{effort}"'] if effort else []
        return options + (settings if isinstance(settings, list) else [])

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
        return [*self._options(model, effort, settings), prompt]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all") -> list[str]:
        return ["resume", session_id, "-C", cwd, *self._options(model, effort, settings), prompt]

    def hook_settings(self, program: list[str], windows: bool, *, state: Path | None = None,
                      cwd: str | None = None, home: Path | None = None) -> list[str]:
        arguments = ["--dangerously-bypass-hook-trust"]
        for event in CODEX_EVENTS:
            arguments += ["-c", f"hooks.{event}=" + _toml([{"hooks": [_codex_hook(program, event, windows)]}])]
        return arguments
