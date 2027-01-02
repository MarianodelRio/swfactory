"""Grok Build (`grok`) provider adapter.

Interactive only: `-p` / `--single` bills API credits, so launch arguments never include them.
Hooks, trust, and `handle_event` are part 2.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from swfactory.adapters.agents.base import (
    AgentProvider,
    Mcp,
    Settings,
    env_dir,
    is_number,
    text_limit_window,
)
from swfactory.core import clock, system
from swfactory.domain.records import TaskSession

# `grok models`: a bullet line, and the "Default model:" line above the list.
_BULLET = re.compile(r"^\s*([*+-])\s+(\S+)(?:\s+\(default\))?\s*$")
_DEFAULT = re.compile(r"^Default model:\s*(\S+)\s*$")
# A 403 spending limit or a rate limit. Other text is not a usage window.
_LIMIT_MARKS = ("spending-limit", "rate-limit", "rate limit", "status 403")

_models_lock = threading.Lock()
_cached_models: list[dict[str, Any]] | None = None
_models_known = False


def reset_models_cache() -> None:
    """Forget the `grok models` answer so the next call reads it again (tests)."""
    global _cached_models, _models_known
    with _models_lock:
        _cached_models = None
        _models_known = False


def parse_models(text: str) -> list[dict[str, Any]]:
    """Models from `grok models`: `{id, label, default, efforts}` with `label` equal to `id`.

    The default is the `*` bullet, a `(default)` mark, or the `Default model:` line. Efforts are
    empty: Grok accepts any `--reasoning-effort` the person sets."""
    named: str | None = None
    rows: list[tuple[str, bool]] = []
    for line in text.splitlines():
        default = _DEFAULT.match(line.strip())
        if default:
            named = default.group(1)
            continue
        bullet = _BULLET.match(line)
        if bullet:
            model_id = bullet.group(2)
            marked = bullet.group(1) == "*" or "(default)" in line
            rows.append((model_id, marked))
    return [
        {"id": model_id, "label": model_id, "default": marked or model_id == named, "efforts": []}
        for model_id, marked in rows
    ]


def _number(session: Mapping[str, Any], key: str) -> float:
    value = session.get(key)
    return float(value) if is_number(value) else 0.0


def _updates(folder: Path) -> list[Path]:
    """`updates.jsonl` files in the session folders directly under `folder`."""
    found = []
    for session in system.listing(folder)[0]:
        transcript = session / "updates.jsonl"
        if transcript.is_file():
            found.append(transcript)
    return found


class Grok(AgentProvider):
    """Grok Build (`grok`). The session id is chosen here; the program is interactive."""

    name = "grok"
    label = "Grok"
    program = "grok"
    env_var = "SWFACTORY_GROK"
    chooses_session_id = True
    supports_mcp = False
    supports_effort = True
    supports_prompt_file = True

    def home_dir(self, home: Path) -> Path:
        return env_dir("GROK_HOME") or home / ".grok"

    def has_sessions(self, home: Path, accounts: dict[str, Any] | None = None) -> bool:
        return (self.home_dir(home) / "sessions").is_dir()

    def session_roots(self, home: Path, accounts: dict[str, Any] | None = None) -> list[Path]:
        return [self.home_dir(home) / "sessions"]

    def _options(self, model: str | None, effort: str | None, cwd: str | Path | None) -> list[str]:
        options = ["--model", model] if model else []
        options += ["--reasoning-effort", effort] if effort else []
        if cwd is not None:
            options += ["--cwd", str(cwd)]
        return options

    def _prompt(self, prompt: str, prompt_file: str | None) -> list[str]:
        if prompt_file:
            return ["--prompt-file", prompt_file]
        return ["--", prompt]

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None,
                    mcp_file: str | Path | None = None, prompt_file: str | None = None) -> list[str]:
        sid = ["-s", session_id] if session_id else []
        return [*sid, *self._options(model, effort, cwd), *self._prompt(prompt, prompt_file)]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all",
                    mcp_file: str | Path | None = None, prompt_file: str | None = None) -> list[str]:
        return ["--resume", session_id, *self._options(model, effort, cwd), *self._prompt(prompt, prompt_file)]

    def session_files(self, home: Path, workspace: Path, registered: Sequence[TaskSession],
                      gaps: list[str], *, folders: list[Path] | None = None,
                      index: list[dict[str, Any]] | None = None) -> tuple[list[Path], list[Path]]:
        roots = self.session_roots(home) if folders is None else folders
        encoded = quote(str(workspace), safe="")
        found: dict[str, Path] = {}
        for root in roots:
            for path in _updates(root / encoded):
                found.setdefault(system.resolved_key(path), path)
        explicit = {s["id"] for s in registered if s["provider"] == self.name}
        if explicit:
            seen = {path.parent.name for path in found.values()}
            for root in roots:
                for path in (item for project in system.listing(root)[0] for item in _updates(project)):
                    if path.parent.name in explicit:
                        found.setdefault(system.resolved_key(path), path)
                        seen.add(path.parent.name)
            for missing in sorted(explicit - seen):
                gaps.append(f"registered Grok session {missing} is missing")
        return sorted(found.values()), []

    def tokens(self, path: Path) -> dict[str, float]:
        """Counts from `usage.json` beside the transcript (`updates.jsonl`), or in it when `path` is that file.

        `session.inputTokens` already includes the cached read, so `new` is the rest."""
        if path.name == "usage.json":
            usage_path = path
        elif path.is_dir():
            usage_path = path / "usage.json"
        else:
            usage_path = path.with_name("usage.json")
        try:
            data = json.loads(usage_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        session = data.get("session") if isinstance(data, dict) else None
        if not isinstance(session, dict):
            return {}
        fields = ("inputTokens", "cachedReadTokens", "cacheCreationTokens", "outputTokens")
        if not any(is_number(session.get(key)) for key in fields):
            return {}
        cached = _number(session, "cachedReadTokens")
        return {"new": max(0.0, _number(session, "inputTokens") - cached), "cached": cached,
                "written": _number(session, "cacheCreationTokens"), "output": _number(session, "outputTokens")}

    def limit_sessions(self, home: Path, workspace: Path, accounts: dict[str, Any], since: float,
                       *, task_runs: Sequence[Mapping[str, Any]] = (), attempt: int | str | None = None,
                       review_of: Callable[[Path], str | None] | None = None) -> list[dict[str, Any]]:
        found = []
        for run in task_runs:
            if run.get("provider") != self.name:
                continue
            if attempt is not None and run.get("attempt") is not None and run.get("attempt") != attempt:
                continue
            at = clock.parse_time(run.get("last_event_at"))
            if at is None or at.timestamp() < since:
                continue
            stopped = (run.get("last_message") or run.get("error") or "usage limit"
                       if run.get("agent_state") == "limited" else None)
            found.append({"id": run.get("session_id") or run["id"], "provider": self.name, "at": at,
                          "limit": stopped, "review_id": run.get("review_id")})
        return found

    def limit_window(self, text: str, seen_at: datetime, reported: datetime | None) -> str | None:
        lowered = text.lower()
        if not any(mark in lowered for mark in _LIMIT_MARKS):
            return None
        return text_limit_window(text)

    def local_models(self, timeout: float = 3.0) -> list[dict[str, Any]] | None:
        """`grok models`, once per process. None when the program is missing or the text has no models."""
        global _cached_models, _models_known
        with _models_lock:
            if _models_known:
                return _cached_models
            text = system.tool_output(self.command(), ["models"], timeout)
            parsed = parse_models(text) if text else []
            _cached_models = parsed or None
            _models_known = True
            return _cached_models
