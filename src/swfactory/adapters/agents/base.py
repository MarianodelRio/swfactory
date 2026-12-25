"""Base class for coding agent provider adapters."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from swfactory import runs, system, transcripts
from swfactory.output import mask_secrets

# Hook settings: Claude takes a JSON string for `--settings`, Codex/Antigravity a list of
# command-line arguments. None adds nothing.
Settings = str | list[str] | None
Mcp = str | list[str] | None

HOOK_TIMEOUT = 10  # seconds a hook command may take; it only writes one small file
TEXT_LIMIT = 160


def clean_text(value: Any, limit: int = TEXT_LIMIT) -> str | None:
    """Mask secrets, collapse whitespace, and truncate to `limit`."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = " ".join(mask_secrets(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def jsonl_entries(path: Path, size: int | None = None, *, tail: bool = False) -> list[dict[str, Any]]:
    """Read dict entries from a JSONL transcript file, returning [] on OSError."""
    try:
        return transcripts.read_jsonl(path, size, tail=tail)[0]
    except OSError:
        return []


def is_number(value: Any) -> bool:
    """Whether `value` is a usable token count."""
    return type(value) in (int, float) and value >= 0


class TrustError(Exception):
    """A file that cannot be read or edited safely; the message is shown to the person."""


def env_dir(variable: str) -> Path | None:
    """Return an expanded directory path from environment `variable`, or None when unset/blank."""
    value = os.environ.get(variable, "").strip()
    return Path(value).expanduser() if value else None


class AgentProvider:
    """Identity and behavior of one coding agent provider (defaults = 'nothing')."""

    name: str = ""
    label: str = ""
    program: str = ""
    env_var: str = ""
    chooses_session_id: bool = False
    supports_mcp: bool = False

    def command(self) -> list[str]:
        """The command prefix for running this provider, honoring its env override."""
        return system.tool_command(self.program, self.env_var)

    def probe_version(self, timeout: float = 3.0) -> dict[str, Any]:
        """Whether the provider program is installed and its `--version`."""
        return system.probe_version(self.program, self.env_var, timeout)

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
        """Command-line arguments after `command()` for a new interactive session."""
        return [prompt]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all") -> list[str]:
        """Command-line arguments after `command()` to resume an existing session."""
        return [prompt]

    def prompt_note(self, role: str) -> str | None:
        """Extra provider-specific instruction appended to a prompt for `role`, or None."""
        return None

    def hook_settings(self, program: list[str], windows: bool, *, state: Path | None = None,
                      cwd: str | None = None, home: Path | None = None) -> Settings:
        """Hook settings to pass on the command line for one launch."""
        return None

    def prepare_launch(self, state: Path, program: list[str], windows: bool) -> None:
        """Prepare provider state on disk before launching an agent."""

    def warnings(self, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
        """Warnings about launch configuration (e.g. missing MCP servers)."""
        return []

    answers_without_run: tuple[str, ...] = ()  # events answered on stdout even outside a run

    def handle_event(self, event: str, payload: dict[str, Any],
                     root: Path | None = None, run_id: str = "") -> dict[str, Any] | None:
        """Handle one hook event for this provider; return a JSON response for stdout, or None."""
        if root is not None and run_id:
            runs.record_event(root, run_id, event, payload)
        return None

    def transcript_entries(self, path: Path, size: int | None = None, *, tail: bool = False) -> list[dict[str, Any]]:
        """Read transcript entries from `path` (up to `size` bytes from start or `tail`, or all if None)."""
        return []

    def session_files(self, home: Path, workspace: Path, registered: list[dict[str, Any]],
                      gaps: list[str], *, folders: list[Path] | None = None,
                      index: list[dict[str, Any]] | None = None) -> tuple[list[Path], list[Path]]:
        """Root and child session files for `workspace`, recording any missing registered sessions in `gaps`."""
        return [], []

    def subagents(self, home: Path, workspace: Path, *, roots: list[Path] | None = None) -> list[dict[str, Any]]:
        """Subagent sessions this provider keeps on disk for `workspace`."""
        return []

    def tokens(self, path: Path) -> dict[str, float]:
        """Token counts in `path` by kind (`new`, `cached`, `written`, `output`), or empty when none."""
        return {}

    def helper_files(self, run: runs.Run, path: Path) -> tuple[list[Path], list[str]]:
        """Subagent session files beside `path` for `run`, and reasons for any missing recorded ones."""
        return [], []

    trust_id: str = ""
    requires_trust_dir: bool = False

    def trust_files(self, account_homes: list[str]) -> list[Path]:
        """Config files that hold workspace trust for this provider."""
        return []

    def trust_key(self, main: Path) -> str:
        """How this provider names `main` in its trust configuration."""
        return ""

    def edit_trust(self, text: str | None, key: str, file: Path) -> str | None:
        """Return updated config text with `key` trusted, or None when already trusted."""
        return None

    def trust_fix_hint(self, main: Path) -> str:
        """Human-readable instructions for trusting `main` in this provider."""
        return ""
