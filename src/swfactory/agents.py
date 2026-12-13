"""The command line of each agent program: pure functions, no process is started here.

`launcher.py` runs what these return. The program comes from `system.tool_command`, so a test (or a
person) can point `SWFACTORY_CLAUDE` / `SWFACTORY_CODEX` at another program.

Raises FactoryError `session_unknown` (EXIT_PRECONDITION) when a session cannot be resumed because
its id is not known (Codex tells it only once it started).
"""

from __future__ import annotations

from swfactory import system
from swfactory.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError

# Hook settings, filled in when the hooks are wired: Claude takes a JSON string for `--settings`,
# Codex a list of `key=value` pairs for `-c`. None adds nothing.
Settings = str | list[str] | None


def program(provider: str) -> list[str]:
    if provider not in ("claude", "codex"):
        raise FactoryError("unknown_provider", f"unknown agent provider '{provider}'", EXIT_USAGE)
    return system.tool_command(provider, f"SWFACTORY_{provider.upper()}")


def _claude_options(model: str | None, effort: str | None, settings: Settings) -> list[str]:
    options = ["--model", model] if model else []
    options += ["--effort", effort] if effort else []
    if isinstance(settings, str) and settings:
        options += ["--settings", settings]
    return options


def _codex_options(model: str | None, effort: str | None, settings: Settings) -> list[str]:
    options = ["-m", model] if model else []
    options += ["-c", f'model_reasoning_effort="{effort}"'] if effort else []
    for pair in settings if isinstance(settings, list) else []:
        options += ["-c", pair]
    return options


def launch_argv(provider: str, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                settings: Settings = None) -> list[str]:
    """A new interactive session that starts with `prompt`. Claude gets the session id to use;
    Codex ignores it (it chooses its own, and says so through its SessionStart hook)."""
    command = program(provider)
    if provider == "claude":
        sid = ["--session-id", session_id] if session_id else []
        return [*command, *sid, *_claude_options(model, effort, settings), prompt]
    return [*command, *_codex_options(model, effort, settings), prompt]


def resume_argv(provider: str, session_id: str | None, prompt: str, model: str | None, effort: str | None,
                cwd: str, settings: Settings = None) -> list[str]:
    """The same session again, continuing with `prompt`."""
    command = program(provider)
    if not session_id:
        raise FactoryError("session_unknown", f"the {provider} session id is not known yet, so it cannot be "
                           "resumed", EXIT_PRECONDITION)
    if provider == "claude":
        return [*command, "--resume", session_id, *_claude_options(model, effort, settings), prompt]
    return [*command, "resume", session_id, "-C", cwd, *_codex_options(model, effort, settings), prompt]
