"""Codex provider adapter."""

from __future__ import annotations

import json
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from swfactory import system
from swfactory.adapters.agents.base import (
    HOOK_TIMEOUT,
    AgentProvider,
    Mcp,
    Settings,
    clean_text,
    is_number,
    jsonl_entries,
)
from swfactory.clock import iso
from swfactory.telemetry import TOKEN_FIELDS, jsonl

ACTIVE_SECONDS = 30  # a Codex session that wrote less than this ago is "running"
CODEX_DAYS = 3  # Codex sessions older than this are not scanned
INDEX_SECONDS = 2.0  # one scan of the Codex sessions serves every task of one board refresh

_metas: dict[Path, tuple[int, int, dict[str, Any] | None]] = {}
_index_cache: dict[Path, tuple[float, dict[str, list[dict[str, Any]]]]] = {}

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


def rollouts(root: Path) -> list[Path]:
    """Every `<year>/<month>/<day>/rollout-*.jsonl` under a Codex sessions folder."""
    days = [root]
    for _ in range(3):
        days = [child for folder in days for child in system.listing(folder)[0]]
    return [p for day in days for p in system.listing(day)[1]
            if p.name.startswith("rollout-") and p.name.endswith(".jsonl")]


def meta(path: Path) -> dict[str, Any] | None:
    """The `payload` of a Codex rollout's first line, read again only when the file changes."""
    try:
        stat = path.stat()
        cached = _metas.get(path)
        if cached and cached[:2] == (stat.st_mtime_ns, stat.st_size):
            return cached[2]
        with path.open(encoding="utf-8", errors="replace") as handle:
            parsed = json.loads(handle.readline()).get("payload", {})
    except (OSError, ValueError, AttributeError):
        return None
    if len(_metas) > system.CACHED_PATHS:
        _metas.clear()
    _metas[path] = (stat.st_mtime_ns, stat.st_size, parsed if isinstance(parsed, dict) else None)
    return _metas[path][2]


def _parent(source: Any) -> str | None:
    if not isinstance(source, dict):
        return None
    sub = source.get("subagent")
    if not isinstance(sub, dict):
        return None
    spawn = sub.get("thread_spawn", sub)
    return str(spawn["parent_thread_id"]) if isinstance(spawn, dict) and spawn.get("parent_thread_id") else None


def index(home: Path) -> list[dict[str, Any]]:
    indexed = []
    for path in sorted(rollouts(home / ".codex" / "sessions")):
        parsed = meta(path)
        if parsed is None or not isinstance(parsed.get("cwd"), str):
            continue
        indexed.append({"id": str(parsed.get("id") or path.stem), "path": path, "cwd": parsed["cwd"],
                        "parent": _parent(parsed.get("source")), "source": parsed.get("source"),
                        "timestamp": parsed.get("timestamp")})
    return indexed


def select(indexed: list[dict[str, Any]], workspace: Path, registered: list[dict[str, Any]],
           gaps: list[str]) -> list[dict[str, Any]]:
    explicit = {s["id"]: s for s in registered if s["provider"] == "codex"}
    selected: dict[str, dict[str, Any]] = {}
    for row in indexed:
        if row["id"] in explicit or system.same_path(row["cwd"], workspace):
            declared_parent = explicit.get(row["id"], {}).get("parent")
            if row["parent"] and declared_parent and row["parent"] != declared_parent:
                gaps.append(f"Codex session {row['id']} has conflicting registered and provider parent ids")
            selected[str(row["path"])] = {**row, "parent": row["parent"] or declared_parent,
                                           "attribution": "registered" if row["id"] in explicit else "workspace",
                                           "role": explicit.get(row["id"], {}).get("role", "unknown")}
    while True:
        ids = {r["id"] for r in selected.values()}
        added = [{**r, "attribution": "descendant", "role": "subagent"} for r in indexed
                 if r["parent"] in ids and str(r["path"]) not in selected]
        if not added:
            break
        selected.update({str(r["path"]): r for r in added})
    found = {r["id"] for r in selected.values()}
    for missing in sorted(explicit.keys() - found):
        gaps.append(f"registered Codex session {missing} is missing")
    return list(selected.values())


def _scan(root: Path) -> dict[str, list[dict[str, Any]]]:
    if not root.is_dir():
        return {}
    since = time.time() - CODEX_DAYS * 86400
    by_cwd: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(rollouts(root)):
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if modified < since:
            continue
        parsed = meta(path)
        if parsed is None or not isinstance(parsed.get("cwd"), str):
            continue
        by_cwd.setdefault(system.path_key(parsed["cwd"]), []).append({
            "id": parsed.get("id") or path.stem, "provider": "codex",
            "subagent": "subagent" in json.dumps(parsed.get("source", "")).lower(),
            "label": clean_text(parsed.get("agent_nickname") or parsed.get("agent_role")),
            "started": parsed.get("timestamp"), "last_activity": iso(modified),
            "running": time.time() - modified < 2 * ACTIVE_SECONDS})
    return by_cwd


def sessions(home: Path, workspace: Path) -> list[dict[str, Any]]:
    """Recent Codex sessions run in `workspace`; those whose `source` names a subagent count as
    subagents. Unreadable or unknown files are skipped."""
    root = home / ".codex" / "sessions"
    cached = _index_cache.get(root)
    if cached is None or time.monotonic() - cached[0] > INDEX_SECONDS:
        cached = (time.monotonic(), _scan(root))
        _index_cache[root] = cached
    return cached[1].get(system.path_key(workspace), [])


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

    def transcript_entries(self, path: Path, size: int | None = None, *, tail: bool = False) -> list[dict[str, Any]]:
        return jsonl_entries(path, size, tail=tail)

    def session_files(self, home: Path, workspace: Path, registered: list[dict[str, Any]],
                      gaps: list[str], *, folders: list[Path] | None = None,
                      index: list[dict[str, Any]] | None = None) -> tuple[list[Path], list[Path]]:
        indexed = globals()["index"](home) if index is None else index
        selected = select(indexed, workspace, registered, gaps)
        return ([r["path"] for r in selected if not r["parent"]],
                [r["path"] for r in selected if r["parent"]])

    def subagents(self, home: Path, workspace: Path, *, roots: list[Path] | None = None) -> list[dict[str, Any]]:
        return [s for s in sessions(home, workspace) if s["subagent"]]

    def tokens(self, path: Path) -> dict[str, float]:
        """Codex's cumulative `token_count` events (the last one counts), or the sum of per-turn usages.
        Its input tokens include the cached ones."""
        latest: dict[str, float] = {}
        turns: dict[str, float] = {}
        for event in jsonl(path):
            payload = event.get("payload") if isinstance(event, dict) else None
            if not isinstance(payload, dict):
                continue
            kind = payload.get("type") or event.get("type")
            info = payload.get("info")
            total = info.get("total_token_usage") if isinstance(info, dict) else None
            if kind == "token_count" and isinstance(total, dict):
                latest = {k: float(total[k]) for k in TOKEN_FIELDS if is_number(total.get(k))}
            elif kind == "turn.completed" and isinstance(payload.get("usage"), dict):
                for key in TOKEN_FIELDS:
                    if is_number(payload["usage"].get(key)):
                        turns[key] = turns.get(key, 0) + payload["usage"][key]
        used = latest or turns
        if not used:
            return {}
        cached = used.get("cached_input_tokens", 0)
        return {"new": max(0, used.get("input_tokens", 0) - cached), "cached": cached,
                "written": used.get("cache_write_input_tokens", 0), "output": used.get("output_tokens", 0)}
