"""The command line of each agent program: pure functions, no process is started here.

`launcher.py` runs what these return. The program comes from `system.tool_command`, so a test (or a
person) can point `SWFACTORY_CLAUDE` / `SWFACTORY_CODEX` at another program.

Raises FactoryError `session_unknown` (EXIT_PRECONDITION) when a session cannot be resumed because
its id is not known (Codex tells it only once it started).
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from swfactory import antigravity, config, system
from swfactory.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError

# Hook settings: Claude takes a JSON string for `--settings`, Codex a list of command-line arguments
# (`-c key=value` pairs and flags). None adds nothing.
Settings = str | list[str] | None
Mcp = str | list[str] | None

HOOK_TIMEOUT = 10  # seconds a hook command may take; it only writes one small file

# The events whose hooks we install (what `runs.record_event` understands). PreToolUse is left out on
# purpose: it would cost a process per tool call, and PostToolUse already says "working again".
CLAUDE_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Notification", "PermissionRequest", "Stop",
                 "StopFailure", "SubagentStart", "SubagentStop", "Interrupt", "SessionEnd")
CODEX_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PermissionRequest", "Stop", "SubagentStart",
                "SubagentStop", "Interrupt", "SessionEnd")


def program(provider: str) -> list[str]:
    if provider not in config.AGENT_NAMES:
        raise FactoryError("unknown_provider", f"unknown agent provider '{provider}'", EXIT_USAGE)
    return system.tool_command(config.AGENT_PROGRAMS.get(provider, provider), f"SWFACTORY_{provider.upper()}")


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


def _claude_options(model: str | None, effort: str | None, settings: Settings, mcp: Mcp = "all",
                    cwd: str | Path | None = None) -> list[str]:
    options = ["--model", model] if model else []
    options += ["--effort", effort] if effort else []
    if isinstance(settings, str) and settings:
        options += ["--settings", settings]
    cfg_json, _ = mcp_config(mcp, cwd)
    if cfg_json is not None:
        options += ["--strict-mcp-config", "--mcp-config", cfg_json]  # takes several values: see `--` below
    return options


def _codex_options(model: str | None, effort: str | None, settings: Settings, mcp: Mcp = "all") -> list[str]:
    options = ["-m", model] if model else []
    options += ["-c", f'model_reasoning_effort="{effort}"'] if effort else []
    return options + (settings if isinstance(settings, list) else [])


def _antigravity_options(model: str | None, effort: str | None, settings: Settings, mcp: Mcp = "all") -> list[str]:
    options = ["--model", model] if model else []
    options += ["--effort", effort] if effort else []
    return options + (settings if isinstance(settings, list) else [])


def launch_argv(provider: str, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
    """A new interactive session that starts with `prompt`. Claude gets the session id to use;
    Codex and Antigravity ignore it (they choose their own, and say so through SessionStart)."""
    command = program(provider)
    if provider == "claude":  # `--` ends the options, so none of them can take the prompt as its value
        sid = ["--session-id", session_id] if session_id else []
        return [*command, *sid, *_claude_options(model, effort, settings, mcp, cwd), "--", prompt]
    if provider == "antigravity":
        return [*command, *_antigravity_options(model, effort, settings, mcp), "--prompt-interactive", prompt]
    return [*command, *_codex_options(model, effort, settings, mcp), prompt]


def resume_argv(provider: str, session_id: str | None, prompt: str, model: str | None, effort: str | None,
                cwd: str, settings: Settings = None, mcp: Mcp = "all") -> list[str]:
    """The same session again, continuing with `prompt`."""
    command = program(provider)
    if not session_id:
        raise FactoryError("session_unknown", f"the {provider} session id is not known yet, so it cannot be "
                           "resumed", EXIT_PRECONDITION)
    if provider == "claude":
        return [*command, "--resume", session_id, *_claude_options(model, effort, settings, mcp, cwd), "--", prompt]
    if provider == "antigravity":
        return [*command, "--conversation", session_id, *_antigravity_options(model, effort, settings, mcp),
                "--prompt-interactive", prompt]
    return [*command, "resume", session_id, "-C", cwd, *_codex_options(model, effort, settings, mcp), prompt]


# ---- hooks

def swfactory_program() -> list[str]:
    """The command that runs this `swfactory`: the one that is running now, else the one on PATH, else
    this Python's module."""
    name = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if name is not None and name.stem.lower() == "swfactory" and name.is_file():
        return [str(name.resolve())]
    if name is not None and name.stem == "__main__":  # `python -m swfactory`: PATH may hold another copy
        return [sys.executable, "-m", "swfactory"]
    if found := shutil.which("swfactory"):
        return [found]
    return [sys.executable, "-m", "swfactory"]


def _powershell(argv: list[str]) -> str:
    """One PowerShell command: `& 'program' 'arg' ...` (single quotes, doubled inside)."""
    quotes = {ord(c): c * 2 for c in "'\u2018\u2019\u201a\u201b"}  # PowerShell treats the curly ones as quotes
    return "& " + " ".join("'" + part.translate(quotes) + "'" for part in argv)


def _claude_hook(program: list[str], event: str, windows: bool) -> dict[str, object]:
    argv = [*program, "agent-event", event]
    # Claude runs a hook command through `sh -c` (macOS, Linux) and, on Windows, through Git Bash
    # when it is installed and PowerShell when not: ask for PowerShell, whose quoting we know.
    hook: dict[str, object] = {"type": "command", "command": _powershell(argv) if windows else shlex.join(argv),
                               "timeout": HOOK_TIMEOUT}
    if windows:
        hook["shell"] = "powershell"
    return hook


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


def hook_settings(provider: str, program: list[str] | None = None, windows: bool | None = None,
                  state: Path | None = None, cwd: str | None = None, home: Path | None = None) -> Settings:
    """What an agent needs to call `swfactory agent-event <Event>` on its hooks, for one launch.

    `program` is the `swfactory` command (default `swfactory_program()`); `windows` forces or forbids
    the Windows quoting (default: this system). Claude: the JSON for `--settings`. Codex: the arguments
    for the hooks (`-c hooks.<Event>=...`) and the flag that skips its hook trust prompt, which a hook
    passed on the command line would otherwise trigger. Antigravity: `--add-dir` and `--settings`."""
    if provider not in config.AGENT_NAMES:
        raise FactoryError("unknown_provider", f"unknown agent provider '{provider}'", EXIT_USAGE)
    command = swfactory_program() if program is None else program
    windows = system.WINDOWS if windows is None else windows
    if provider == "claude":
        hooks = {event: [{"hooks": [_claude_hook(command, event, windows)]}] for event in CLAUDE_EVENTS}
        return json.dumps({"hooks": hooks}, ensure_ascii=False)
    if provider == "antigravity":
        folder = antigravity.hooks_dir(state) if state is not None else Path("antigravity")
        return antigravity.launch_settings(command, windows, folder, cwd, home)
    arguments = ["--dangerously-bypass-hook-trust"]
    for event in CODEX_EVENTS:
        arguments += ["-c", f"hooks.{event}=" + _toml([{"hooks": [_codex_hook(command, event, windows)]}])]
    return arguments
