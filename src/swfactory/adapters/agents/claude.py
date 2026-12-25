"""Claude Code provider adapter."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

from swfactory import system
from swfactory.adapters.agents.base import HOOK_TIMEOUT, AgentProvider, Mcp, Settings

# The events whose hooks we install (what `runs.record_event` understands). PreToolUse is left out on
# purpose: it would cost a process per tool call, and PostToolUse already says "working again".
CLAUDE_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Notification", "PermissionRequest", "Stop",
                 "StopFailure", "SubagentStart", "SubagentStop", "Interrupt", "SessionEnd")


def mcp_config(mcp: Mcp, cwd: str | Path | None = None) -> tuple[str | None, list[str]]:
    """The `--mcp-config` JSON for Claude Code and any warnings for names absent from `.mcp.json`."""
    if mcp in (None, "all"):
        return None, []
    if mcp == "none":
        return '{"mcpServers":{}}', []
    if not isinstance(mcp, list):
        return None, []
    servers: dict[str, Any] = {}
    if cwd is not None:
        try:
            data = json.loads((Path(cwd) / ".mcp.json").read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
                servers = data["mcpServers"]
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    selected = {name: servers[name] for name in mcp if name in servers}
    warnings = [f"agents.mcp: '{name}' was not found in .mcp.json and will be skipped"
                for name in mcp if name not in servers]
    return json.dumps({"mcpServers": selected}, separators=(",", ":")), warnings


def _claude_hook(program: list[str], event: str, windows: bool) -> dict[str, object]:
    argv = [*program, "agent-event", event]
    # Claude runs a hook command through `sh -c` (macOS, Linux) and, on Windows, through Git Bash
    # when it is installed and PowerShell when not: ask for PowerShell, whose quoting we know.
    hook: dict[str, object] = {"type": "command", "command": system.powershell(argv) if windows else shlex.join(argv),
                               "timeout": HOOK_TIMEOUT}
    if windows:
        hook["shell"] = "powershell"
    return hook


class Claude(AgentProvider):
    """Claude Code (`claude`) provider."""

    name = "claude"
    label = "Claude"
    program = "claude"
    env_var = "SWFACTORY_CLAUDE"
    chooses_session_id = True
    supports_mcp = True

    def _options(self, model: str | None, effort: str | None, settings: Settings, mcp: Mcp = "all",
                 cwd: str | Path | None = None) -> list[str]:
        options = ["--model", model] if model else []
        options += ["--effort", effort] if effort else []
        if isinstance(settings, str) and settings:
            options += ["--settings", settings]
        cfg_json, _ = mcp_config(mcp, cwd)
        if cfg_json is not None:
            options += ["--strict-mcp-config", "--mcp-config", cfg_json]  # takes several values: see `--` below
        return options

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
        # `--` ends the options, so none of them can take the prompt as its value.
        sid = ["--session-id", session_id] if session_id else []
        return [*sid, *self._options(model, effort, settings, mcp, cwd), "--", prompt]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all") -> list[str]:
        return ["--resume", session_id, *self._options(model, effort, settings, mcp, cwd), "--", prompt]

    def hook_settings(self, program: list[str], windows: bool, *, state: Path | None = None,
                      cwd: str | None = None, home: Path | None = None) -> str:
        hooks = {event: [{"hooks": [_claude_hook(program, event, windows)]}] for event in CLAUDE_EVENTS}
        return json.dumps({"hooks": hooks}, ensure_ascii=False)

    def warnings(self, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
        return mcp_config(mcp, cwd)[1] if isinstance(mcp, list) else []
