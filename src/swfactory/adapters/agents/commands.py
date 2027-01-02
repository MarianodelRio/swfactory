"""The command line of each agent program: pure functions, no process is started here.

`supervisor/launcher.py` runs what these return. The program comes from `system.tool_command`, so a test (or a
person) can point `SWFACTORY_CLAUDE` / `SWFACTORY_CODEX` / `SWFACTORY_ANTIGRAVITY` / `SWFACTORY_GROK`
at another program.

Raises FactoryError `session_unknown` (EXIT_PRECONDITION) when a session cannot be resumed because
its id is not known (Codex tells it only once it started).
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from swfactory.adapters import agents as agent_providers
from swfactory.adapters.agents.base import Mcp, Settings
from swfactory.adapters.agents.claude import CLAUDE_EVENTS, mcp_config
from swfactory.adapters.agents.codex import CODEX_EVENTS
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError

__all__ = [
    "CLAUDE_EVENTS",
    "CODEX_EVENTS",
    "Mcp",
    "Settings",
    "hook_settings",
    "launch_argv",
    "mcp_config",
    "program",
    "prompt_note",
    "resume_argv",
    "swfactory_program",
    "warnings",
]


def program(provider: str) -> list[str]:
    return agent_providers.get(provider).command()


def prompt_note(provider: str, role: str) -> str | None:
    """The provider's extra instruction for `role`; None for an unknown provider (as before the registry)."""
    adapter = agent_providers.find(provider)
    return adapter.prompt_note(role) if adapter else None


def warnings(provider: str, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
    """The provider's launch configuration warnings; none for an unknown provider."""
    adapter = agent_providers.find(provider)
    return adapter.warnings(mcp, cwd) if adapter else []


def launch_argv(provider: str, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None,
                mcp_file: str | Path | None = None, prompt_file: str | None = None,
                read_only: bool = False) -> list[str]:
    """A new interactive session that starts with `prompt`."""
    adapter = agent_providers.get(provider)
    return [*program(provider), *adapter.launch_args(prompt, model, effort, session_id, settings, mcp, cwd,
                                                     mcp_file, prompt_file, read_only=read_only)]


def resume_argv(provider: str, session_id: str | None, prompt: str, model: str | None, effort: str | None,
                cwd: str, settings: Settings = None, mcp: Mcp = "all",
                mcp_file: str | Path | None = None, prompt_file: str | None = None,
                read_only: bool = False) -> list[str]:
    """The same session again, continuing with `prompt`."""
    adapter = agent_providers.get(provider)
    if not session_id:
        raise FactoryError("session_unknown", f"the {provider} session id is not known yet, so it cannot be "
                           "resumed", EXIT_PRECONDITION)
    return [*program(provider), *adapter.resume_args(session_id, prompt, model, effort, cwd, settings, mcp,
                                                     mcp_file, prompt_file, read_only=read_only)]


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


def hook_settings(provider: str, program: list[str] | None = None, windows: bool | None = None,
                  state: Path | None = None, cwd: str | None = None, home: Path | None = None) -> Settings:
    """What an agent needs to call `swfactory agent-event <Event>` on its hooks, for one launch.

    `program` is the `swfactory` command (default `swfactory_program()`); `windows` forces or forbids
    the Windows quoting (default: this system)."""
    adapter = agent_providers.get(provider)
    command = swfactory_program() if program is None else program
    is_windows = system.WINDOWS if windows is None else windows
    return adapter.hook_settings(command, is_windows, state=state, cwd=cwd, home=home)
