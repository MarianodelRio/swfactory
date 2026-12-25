"""Antigravity (`agy`) provider adapter."""

from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path
from typing import Any

from swfactory import system
from swfactory.adapters.agents.base import HOOK_TIMEOUT, AgentProvider, Mcp, Settings

HOOK_EVENTS = ("SessionStart", "PreInvocation", "Stop")
SETTINGS_SUBPATH = Path(".gemini") / "antigravity-cli" / "settings.json"


def hooks_dir(state: Path) -> Path:
    return state / "antigravity"


def hooks_file(state: Path) -> Path:
    return hooks_dir(state) / ".agents" / "hooks.json"


def _command(argv: list[str], windows: bool) -> str:
    return subprocess.list2cmdline(argv) if windows else shlex.join(argv)


def hooks_payload(program: list[str], windows: bool) -> dict[str, Any]:
    return {
        "swfactory": {
            event: [{
                "type": "command",
                "command": _command([*program, "agent-event", f"antigravity.{event}"], windows),
                "timeout": HOOK_TIMEOUT,
            }]
            for event in HOOK_EVENTS
        }
    }


def write_hooks(state: Path, program: list[str], windows: bool) -> Path:
    """Write `<state>/antigravity/.agents/hooks.json` atomically and return `<state>/antigravity`."""
    path = hooks_file(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    system.write_atomic(path, json.dumps(hooks_payload(program, windows), indent=2, ensure_ascii=False) + "\n")
    return hooks_dir(state)


def user_title_command(home: Path | None = None) -> str | None:
    """Read the person's own `title.command` from `~/.gemini/antigravity-cli/settings.json`, defensively."""
    path = (home or Path.home()) / SETTINGS_SUBPATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    title = data.get("title")
    if not isinstance(title, dict):
        return None
    command = title.get("command")
    return command if isinstance(command, str) and command.strip() else None


def title_command(program: list[str], windows: bool, home: Path | None = None) -> str | None:
    """The `title.command` for `--settings`, or None on Windows when the person already has one."""
    theirs = user_title_command(home)
    if windows:
        if theirs is not None:
            return None
        return _command([*program, "agent-event", "antigravity.Title"], windows=True)
    ours = _command([*program, "agent-event", "antigravity.Title"], windows=False)
    if theirs is None:
        return ours
    return f'payload=$(cat); printf %s "$payload" | {ours}; printf %s "$payload" | {{ {theirs}\n}}'


def launch_settings(program: list[str], windows: bool, hooks_folder: Path, cwd: str | None = None,
                    home: Path | None = None) -> list[str]:
    """The `--add-dir` and `--settings` arguments for launching or resuming `agy`."""
    trusted = [c for c in dict.fromkeys((cwd, str(hooks_folder))) if c]
    settings: dict[str, Any] = {"trustedWorkspaces": trusted}
    if cmd := title_command(program, windows, home):
        settings["title"] = {"type": "command", "command": cmd}
    return ["--add-dir", str(hooks_folder), "--settings", json.dumps(settings, ensure_ascii=False)]


class Antigravity(AgentProvider):
    """Antigravity (`agy`) provider."""

    name = "antigravity"
    label = "Antigravity"
    program = "agy"
    env_var = "SWFACTORY_ANTIGRAVITY"

    def _options(self, model: str | None, settings: Settings) -> list[str]:
        options = ["--model", model] if model else []
        return options + (settings if isinstance(settings, list) else [])

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
        return [*self._options(model, settings), "--prompt-interactive", prompt]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all") -> list[str]:
        return ["--conversation", session_id, *self._options(model, settings), "--prompt-interactive", prompt]

    def prompt_note(self, role: str) -> str | None:
        if role == "lead":
            return (
                "In Antigravity, run `swfactory`, `git commit` and `gh` outside the sandbox "
                "(BypassSandbox: true) from the start: inside it they cannot see the project's state."
            )
        if role == "reviewer":
            return (
                "Antigravity: run `swfactory` commands with `BypassSandbox: true`; "
                "read diffs one file at a time (`agy` cuts long output)."
            )
        return None

    def hook_settings(self, program: list[str], windows: bool, *, state: Path | None = None,
                      cwd: str | None = None, home: Path | None = None) -> list[str]:
        folder = hooks_dir(state) if state is not None else Path("antigravity")
        return launch_settings(program, windows, folder, cwd, home)

    def prepare_launch(self, state: Path, program: list[str], windows: bool) -> None:
        write_hooks(state, program, windows)
