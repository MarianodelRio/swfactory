"""Base class for coding agent provider adapters."""

from __future__ import annotations

import json
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, TypeGuard

from swfactory.adapters import transcripts
from swfactory.core import clock, system
from swfactory.core.output import redact_secrets
from swfactory.domain.records import RunRecord, TaskSession

# Hook settings: Claude takes a JSON string for `--settings`, Codex/Antigravity a list of
# command-line arguments. None adds nothing.
Settings = str | list[str] | None
Mcp = str | list[str] | None

HOOK_TIMEOUT = 10  # seconds a hook command may take; it only writes one small file
TEXT_LIMIT = 160
LIMIT_TAIL_BYTES = 64 * 1024  # limit detection reads no more than this of each transcript
LIMIT_NEWEST = 12  # transcripts of one workspace read per provider
# The folder under `.factory/state` every agent's sandbox can write (Antigravity's hooks live in it too).
SHARED_DIR = "antigravity"
TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                "output_tokens", "reasoning_output_tokens", "total_tokens")
BAD: Any = object()  # what `jsonl` yields for a line that is not JSON


def jsonl(path: Path) -> Iterator[Any]:
    """The values of a JSON-lines file, one line at a time (BAD for a malformed one). The file is opened
    now, so an unreadable one raises OSError here; undecodable bytes are replaced."""
    handle = path.open(encoding="utf-8", errors="replace")

    def lines() -> Iterator[Any]:
        with handle:
            for line in handle:
                try:
                    yield json.loads(line)
                except ValueError:
                    yield BAD

    return lines()


def content_text(content: Any) -> str:
    """Extract plain text from a string or list of content blocks."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(str(b.get("text", "")) for b in content
                     if isinstance(b, dict) and b.get("type") in ("text", "input_text", "output_text"))


def recent_files(paths: list[Path], since: float) -> list[Path]:
    """Files modified at or after `since`, newest first."""
    stamped = []
    for path in paths:
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if modified >= since:
            stamped.append((modified, path))
    return [path for _, path in sorted(stamped, reverse=True)]


def tail_limit_sessions(
    provider: str,
    paths: list[Path],
    since: float,
    parse_entry: Callable[[dict[str, Any]], tuple[str, str] | None],
    review_of: Callable[[Path], str | None] | None = None,
    tail_bytes: int = LIMIT_TAIL_BYTES,
) -> list[dict[str, Any]]:
    """Read the tail of each transcript in `paths` for its newest activity or usage-limit entry."""
    found = []
    for path in paths:
        for entry in reversed(jsonl_entries(path, tail_bytes, tail=True)):
            said, at = parse_entry(entry), clock.parse_time(entry.get("timestamp"))
            if said and at and at.timestamp() >= since:
                break
        else:
            continue
        found.append({
            "id": path.stem,
            "provider": provider,
            "at": at,
            "limit": said[1] if said[0] == "limit" else None,
            "review_id": review_of(path) if review_of else None,
        })
    return found


def text_limit_window(text: str) -> str:
    """Classify a limit message as `weekly` or `session` from its wording."""
    return "weekly" if "weekly" in text.lower() else "session"


def clean_text(value: Any, limit: int = TEXT_LIMIT) -> str | None:
    """Mask secrets, collapse whitespace, and truncate to `limit`."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = " ".join(redact_secrets(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


JSONL_CACHE_MAX = 256
_jsonl_lock = threading.Lock()
_jsonl_cache: OrderedDict[tuple[str, int, int, int | None, bool], list[dict[str, Any]]] = OrderedDict()


def jsonl_entries(path: Path, size: int | None = None, *, tail: bool = False) -> list[dict[str, Any]]:
    """Read dict entries from a JSONL transcript file, returning [] on OSError."""
    try:
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns, size, tail)
        with _jsonl_lock:
            cached = _jsonl_cache.get(key)
            if cached is not None:
                _jsonl_cache.move_to_end(key)
                return list(cached)
        entries = transcripts.read_jsonl(path, size, tail=tail)[0]
    except OSError:
        return []
    with _jsonl_lock:
        _jsonl_cache[key] = entries
        _jsonl_cache.move_to_end(key)
        while len(_jsonl_cache) > JSONL_CACHE_MAX:
            _jsonl_cache.popitem(last=False)
    return list(entries)


def is_number(value: Any) -> TypeGuard[int | float]:
    """Whether `value` is a usable token count."""
    return type(value) in (int, float) and value >= 0


class TrustError(Exception):
    """A file that cannot be read or edited safely; the message is shown to the person."""


@dataclass(frozen=True)
class RepoPlan:
    """Repository file edits, respected files, and warnings from one provider's `init` step."""

    writes: tuple[tuple[str, str, str], ...] = ()  # (path, content, reason)
    respect: tuple[tuple[str, str], ...] = ()  # (path, reason)
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class EventOutcome:
    """Outcome of handling one provider hook event: optional stdout JSON and optional `(event, payload)` to record."""

    response: dict[str, Any] | None = None
    record: tuple[str, dict[str, Any]] | None = None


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
    supports_effort: bool = True
    supports_prompt_file: bool = False  # a long prompt is a path (`--prompt-file`) instead of a pointer sentence
    repo_settings_file: str | None = None
    repo_settings_defaults: Mapping[str, Any] = MappingProxyType({})
    init_templates: Mapping[str, str] = MappingProxyType({})
    init_warnings: tuple[str, ...] = ()
    installs_first = False  # `init` plans its repository files before the others' (Codex's settings, as before)

    def command(self) -> list[str]:
        """The command prefix for running this provider, honoring its env override."""
        return system.tool_command(self.program, self.env_var)

    def probe_version(self, timeout: float = 3.0) -> dict[str, Any]:
        """Whether the provider program is installed and its `--version`."""
        return system.probe_version(self.program, self.env_var, timeout)

    def local_models(self, timeout: float = 3.0) -> list[dict[str, Any]] | None:
        """Models this provider reports itself when Orca's catalog has none for it, or None.

        The same shape as a catalog entry: `{id, label, default, efforts}`."""
        return None

    def home_dir(self, home: Path) -> Path | None:
        """Default state/config folder for this provider under `home`, or None."""
        return None

    def has_sessions(self, home: Path, accounts: dict[str, Any] | None = None) -> bool:
        """Whether this provider has a local session/state folder on disk."""
        folder = self.home_dir(home)
        return folder is not None and folder.is_dir()

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None,
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
        """Command-line arguments after `command()` for a new interactive session.

        `prompt_file`, when set, is a path the provider may pass instead of `prompt`."""
        return [prompt]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all",
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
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

    def install_hooks(self, program: list[str], windows: bool, *, home: Path | None = None) -> Path | None:
        """Write this provider's global hook file. The path when this call changed it, else None."""
        return None

    def hook_status(self, program: list[str], windows: bool, *, home: Path | None = None) -> dict[str, Any] | None:
        """Whether the global hook file is present and matches `program`, or None when there is none."""
        return None

    def warnings(self, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
        """Warnings about launch configuration (e.g. missing MCP servers)."""
        return []

    answers_without_run: tuple[str, ...] = ()  # events answered on stdout even outside a run

    def handle_event(self, event: str, payload: dict[str, Any],
                     *, current_state: str | None = None,
                     transcript_path: str | None = None) -> EventOutcome:
        """Handle one hook event for this provider; return stdout JSON and/or a `(event, payload)` to record."""
        return EventOutcome(record=(event, payload))

    def session_roots(self, home: Path, accounts: dict[str, Any] | None = None) -> list[Path]:
        """Folders of all workspaces' sessions, found once and passed to `subagents` as `roots`."""
        return []

    def session_files(self, home: Path, workspace: Path, registered: Sequence[TaskSession],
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

    def helper_files(self, run: RunRecord, path: Path) -> tuple[list[Path], list[str]]:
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

    permission_rules: tuple[str, ...] = ()  # allow rules of the person's own settings that its agents need

    def permissions_file(self) -> Path | None:
        """The config file that holds the saved allow rules, or None when none are needed."""
        return None

    def missing_permissions(self, text: str | None, file: Path) -> list[str]:
        """The `permission_rules` that config text lacks."""
        return []

    def add_permissions(self, text: str | None, file: Path) -> str | None:
        """Return updated config text with the missing rules added, or None when none are missing."""
        return None

    def limit_sessions(self, home: Path, workspace: Path, accounts: dict[str, Any], since: float,
                       *, task_runs: Sequence[Mapping[str, Any]] = (), attempt: int | str | None = None,
                       review_of: Callable[[Path], str | None] | None = None) -> list[dict[str, Any]]:
        """Sessions of this provider in `workspace` since `since`, with their latest activity or limit."""
        return []

    def limit_window(self, text: str, seen_at: datetime, reported: datetime | None) -> str | None:
        """Which limit window (`session` or `weekly`) a limit message belongs to, or None."""
        return None

    usage_args: tuple[str, ...] = ()
    usage_source: str | None = None

    def usage_windows(self, raw: Any) -> dict[str, Any]:
        """Extract `{session, weekly}` usage windows from this provider's raw usage output, or empty."""
        return {}

    def local_usage(self, home: Path, accounts: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Read `{session, weekly}` usage windows from local files when `usage_args` is empty, or None."""
        return None

    def accepts_catalog_model(self, model_id: str) -> bool:
        """Whether `model_id` from Orca's catalog is offered by this provider."""
        return True

    def complete_model(self, wanted: str) -> str | None:
        """Complete a human model name (`wanted`) into this provider's model id scheme, or None."""
        return None

    def resolve_unlisted_model(self, wanted: str, effort: str | None,
                               models: list[dict[str, Any]]) -> str | None:
        """Resolve `wanted` when it is not in Orca's `models` list for this provider, or None."""
        return None

    def permission_warnings(self, root: Path, home: Path) -> list[str]:
        """Warnings about provider settings that skip permission prompts."""
        return []

    def read_repo_settings(self, text: str) -> dict[str, Any]:
        """Parse this provider's repository settings file for `repo_settings_defaults` keys."""
        return {}

    def plan_install(self, read: Callable[[str], str | None],
                     missing_settings: Mapping[str, Any]) -> RepoPlan:
        """Repository config writes, respected files, and warnings for `init`."""
        return RepoPlan()
