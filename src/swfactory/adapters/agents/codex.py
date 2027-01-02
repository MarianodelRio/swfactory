"""Codex provider adapter."""

from __future__ import annotations

import copy
import json
import os
import re
import shlex
import subprocess
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from swfactory.adapters import hosts
from swfactory.adapters.agents.base import (
    HOOK_TIMEOUT,
    LIMIT_NEWEST,
    LIMIT_TAIL_BYTES,
    TOKEN_FIELDS,
    AgentProvider,
    Mcp,
    RepoPlan,
    Settings,
    TrustError,
    clean_text,
    content_text,
    env_dir,
    is_number,
    jsonl,
    jsonl_entries,
    recent_files,
    tail_limit_sessions,
    text_limit_window,
)
from swfactory.core import clock, system
from swfactory.core.clock import iso
from swfactory.domain.records import RunRecord, TaskSession

ACTIVE_SECONDS = 30  # a Codex session that wrote less than this ago is "running"
CODEX_DAYS = 3  # Codex sessions older than this are not scanned
INDEX_SECONDS = 2.0  # one scan of the Codex sessions serves every task of one board refresh
USAGE_NEWEST = 8  # bounded number of newest rollout files scanned for rate limits

_metas: dict[Path, tuple[int, int, dict[str, Any] | None]] = {}
_index_cache: dict[Path, tuple[float, dict[str, list[dict[str, Any]]]]] = {}
ACCOUNT_SECONDS = 60.0  # the host's account list changes when the person adds or switches an account
_account_cache: tuple[float, list[Path]] | None = None

CODEX_FILE = "config.toml"
CODEX_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PermissionRequest", "Stop", "SubagentStart",
                "SubagentStop", "Interrupt", "SessionEnd")
CODEX_LIMIT = re.compile(r"You['’]ve hit your [^\n]{0,40}?limit\s*·\s*resets\b")
# OpenAI's ids for Codex: gpt-<major>[.<minor>][-<tier or variant>...], always lowercase.
GPT_ID = re.compile(r"gpt-\d+(?:\.\d+)?(?:-[a-z0-9]+)*")
# OpenAI's codenames for Codex's current models (it renames this line often; update this list when
# it does). Without the `gpt-` prefix, only these are completed, in either order with the version.
GPT_CODENAMES = ("astra", "sol", "terra", "luna")
GPT_BARE = re.compile(
    r"(?:(?P<name1>{names})-(?P<ver1>\d+(?:\.\d+)?)|(?P<ver2>\d+(?:\.\d+)?)-(?P<name2>{names}))".format(
        names="|".join(GPT_CODENAMES)))


def _gpt_id(wanted: str) -> str | None:
    """What the person said as an OpenAI id ("GPT 6.1 Sol", "Sol 6.1", "gpt6.1-sol" and
    "gpt-6-1-sol" are all `gpt-6.1-sol`), or None when it is not a GPT model (an `o3`, a local
    model, or a codename this version doesn't know)."""
    said = re.sub(r"[\s_]+", "-", wanted.strip().lower())
    said = re.sub(r"^gpt-?(\d+)(?:[-.](\d)(?=-|$))?", lambda m: f"gpt-{m[1]}" + (f".{m[2]}" if m[2] else ""), said)
    if GPT_ID.fullmatch(said):
        return said
    bare = GPT_BARE.fullmatch(said)
    if bare is None:
        return None
    return f"gpt-{bare['ver1'] or bare['ver2']}-{bare['name1'] or bare['name2']}"


def _limit_entry(entry: dict[str, Any]) -> tuple[str, str] | None:
    payload = entry.get("payload")
    if not isinstance(payload, dict):
        return None
    kind, role = payload.get("type"), payload.get("role")
    if kind in ("function_call", "function_call_output", "custom_tool_call", "local_shell_call", "user_message"):
        return "activity", ""
    if kind in ("agent_message", "error", "stream_error"):
        text = str(payload.get("message", ""))
    elif kind == "message" and role in ("user", "assistant"):
        text = content_text(payload.get("content"))
        if role == "user":
            return "activity", text
    else:
        return None
    return ("limit" if CODEX_LIMIT.match(text.strip()) else "activity"), text


def _account_homes(accounts: dict[str, Any] | None) -> list[Path]:
    """The homes of the host-managed Codex accounts; read from the host (a subprocess) at most once
    every ACCOUNT_SECONDS when `accounts` is not given."""
    global _account_cache
    if accounts is None:
        if _account_cache is not None and time.monotonic() - _account_cache[0] <= ACCOUNT_SECONDS:
            return _account_cache[1]
        found = _account_homes(hosts.accounts())
        _account_cache = (time.monotonic(), found)
        return found
    listed = accounts.get("codex") or {}
    return [Path(a["home"]) for a in listed.get("accounts", []) if a.get("home")]


def codex_homes(home: Path, accounts: dict[str, Any] | None = None) -> list[Path]:
    """Every folder Codex may keep sessions and state in: the default one, `$CODEX_HOME`, and
    each host-managed account's. `accounts` is `hosts.accounts()` if already read."""
    bases = [home / ".codex"]
    configured = env_dir("CODEX_HOME")
    if configured is not None:
        bases.append(configured)
    bases.extend(_account_homes(accounts))
    deduped: dict[str, Path] = {}
    for base in bases:
        deduped.setdefault(system.resolved_key(base), base)
    return list(deduped.values())


def _limit_roots(home: Path, accounts: dict[str, Any] | None = None) -> list[Path]:
    return [base / "sessions" for base in codex_homes(home, accounts)]


def _rate_limit_window(window: Any, event_ts: float | None, now_ts: float) -> dict[str, Any] | None:
    if not isinstance(window, dict):
        return None
    used = window.get("used_percent")
    if not isinstance(used, (int, float)) or isinstance(used, bool):
        return None
    clamped = max(0.0, min(100.0, float(used)))
    used_percent: int | float = int(clamped) if clamped.is_integer() else clamped
    reset_ts: float | None = None
    raw_at = window.get("resets_at")
    raw_in = window.get("resets_in_seconds")
    if isinstance(raw_at, (int, float)) and not isinstance(raw_at, bool):
        reset_ts = float(raw_at)
    elif isinstance(raw_at, str):
        parsed = clock.parse_time(raw_at)
        reset_ts = parsed.timestamp() if parsed is not None else None
    elif isinstance(raw_in, (int, float)) and not isinstance(raw_in, bool) and event_ts is not None:
        reset_ts = event_ts + float(raw_in)
    if reset_ts is not None and reset_ts <= now_ts:
        return None
    return {"used_percent": used_percent, "resets_at": iso(reset_ts) if reset_ts is not None else None}


def _rate_limits_from_file(path: Path, now_ts: float) -> dict[str, dict[str, Any] | None] | None:
    for entry in reversed(jsonl_entries(path, LIMIT_TAIL_BYTES, tail=True)):
        if entry.get("type") not in (None, "event_msg"):
            continue
        payload = entry.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            continue
        limits = payload.get("rate_limits")
        if not isinstance(limits, dict):
            continue
        if not isinstance(limits.get("primary"), dict) and not isinstance(limits.get("secondary"), dict):
            continue
        event_dt = clock.parse_time(entry.get("timestamp"))
        event_ts = event_dt.timestamp() if event_dt is not None else None
        return {
            "session": _rate_limit_window(limits.get("primary"), event_ts, now_ts),
            "weekly": _rate_limit_window(limits.get("secondary"), event_ts, now_ts),
        }
    return None


def local_usage(home: Path, accounts: dict[str, Any] | None = None) -> dict[str, dict[str, Any] | None] | None:
    """Latest non-stale `{session, weekly}` rate-limit windows from recent Codex rollout files."""
    every = [p for root in _limit_roots(home, accounts) for p in rollouts(root)]
    now_ts = time.time()
    for path in recent_files(every, 0.0)[:USAGE_NEWEST]:
        found = _rate_limits_from_file(path, now_ts)
        if found is not None:
            return found if (found["session"] or found["weekly"]) else None
    return None


def _limit_files(home: Path, workspace: Path, accounts: dict[str, Any], since: float) -> list[Path]:
    every = [p for root in _limit_roots(home, accounts) for p in rollouts(root)]
    found: list[Path] = []
    for path in recent_files(every, since):
        parsed = meta(path)
        if (parsed is not None and system.same_path(parsed.get("cwd"), workspace)
                and "subagent" not in json.dumps(parsed.get("source", "")).lower()):
            found.append(path)
            if len(found) == LIMIT_NEWEST:
                break
    return found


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


def build_index(home: Path) -> list[dict[str, Any]]:
    indexed = []
    for base in codex_homes(home):
        for path in sorted(rollouts(base / "sessions")):
            parsed = meta(path)
            if parsed is None or not isinstance(parsed.get("cwd"), str):
                continue
            indexed.append({"id": str(parsed.get("id") or path.stem), "path": path, "cwd": parsed["cwd"],
                            "parent": _parent(parsed.get("source")), "source": parsed.get("source"),
                            "timestamp": parsed.get("timestamp")})
    return indexed


def select(indexed: list[dict[str, Any]], workspace: Path, registered: Sequence[TaskSession],
           gaps: list[str]) -> list[dict[str, Any]]:
    explicit = {s["id"]: s for s in registered if s["provider"] == "codex"}
    selected: dict[str, dict[str, Any]] = {}
    for row in indexed:
        if row["id"] in explicit or system.same_path(row["cwd"], workspace):
            declared = explicit.get(row["id"])
            declared_parent = declared["parent"] if declared else None
            if row["parent"] and declared_parent and row["parent"] != declared_parent:
                gaps.append(f"Codex session {row['id']} has conflicting registered and provider parent ids")
            selected[str(row["path"])] = {**row, "parent": row["parent"] or declared_parent,
                                           "attribution": "registered" if declared else "workspace",
                                           "role": declared["role"] if declared else "unknown"}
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
    ws_key = system.path_key(workspace)
    found: list[dict[str, Any]] = []
    now_mono = time.monotonic()
    for base in codex_homes(home):
        root = base / "sessions"
        cached = _index_cache.get(root)
        if cached is None or now_mono - cached[0] > INDEX_SECONDS:
            cached = (now_mono, _scan(root))
            _index_cache[root] = cached
        found.extend(cached[1].get(ws_key, []))
    return found

def _codex_data(text: str | None, file: Path) -> dict[str, Any]:
    try:
        data = tomllib.loads(text or "")
    except tomllib.TOMLDecodeError as exc:
        raise TrustError(f"{file} is not valid TOML ({exc})") from exc
    if not isinstance(data.get("projects", {}), dict):
        raise TrustError(f"{file} has an unexpected shape")
    return data


def _codex_entry(data: dict[str, Any], key: str) -> str | None:
    wanted = os.path.normcase(key) if system.WINDOWS else key
    return next((k for k in data.get("projects", {}) if (os.path.normcase(k) if system.WINDOWS else k) == wanted),
                None)


def _codex_trusted(data: dict[str, Any], key: str) -> bool:
    found = _codex_entry(data, key)
    entry = data["projects"][found] if found is not None else None
    return isinstance(entry, dict) and entry.get("trust_level") == "trusted"


def _toml_key(key: str) -> str:
    return json.dumps(key, ensure_ascii=False)  # a TOML basic string, as Codex writes it


def set_codex_trust(text: str | None, key: str, file: Path) -> str | None:
    """`text` (a `config.toml`) with the repository trusted, or None when it already is. The table
    `[projects."<key>"]` is appended when absent; when present, its `trust_level` is set. The rest of
    the file is not touched."""
    data = _codex_data(text, file)
    if _codex_trusted(data, key):
        return None
    body = text or ""
    line_end = "\r\n" if "\r\n" in body else "\n"
    expected = copy.deepcopy(data)
    found = _codex_entry(data, key)
    if found is None:
        sep = ("" if body.endswith("\n") else line_end) + line_end if body.strip() else ""
        new = f'{body}{sep}[projects.{_toml_key(key)}]{line_end}trust_level = "trusted"{line_end}'
    else:
        new = _set_level(body, found, file, line_end)
    entry = expected.setdefault("projects", {}).setdefault(found if found is not None else key, {})
    if not isinstance(entry, dict):
        raise TrustError(f"{file} has an unexpected value for the project {found}")
    entry["trust_level"] = "trusted"
    if _codex_data(new, file) != expected:  # that one key and nothing else
        raise TrustError(f"{file} could not be edited safely")
    return new


def _set_level(body: str, found: str, file: Path, line_end: str) -> str:
    spellings = {f"[projects.{_toml_key(found)}]"}
    if "'" not in found:
        spellings.add(f"[projects.'{found}']")
    lines = body.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) for s in spellings
                  if line.strip().startswith(s) and line.strip()[len(s):].lstrip()[:1] in ("", "#")), None)
    if start is None:  # an inline table or dotted keys: not edited by text
        raise TrustError(f"{file} writes the project {found} in a form that is not edited safely")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    level = next((i for i in range(start + 1, end) if re.match(r"\s*trust_level\s*=", lines[i])), None)
    if level is not None:
        lines[level] = f'trust_level = "trusted"{line_end if lines[level].endswith(chr(10)) else ""}'
    else:
        if not lines[start].endswith("\n"):
            lines[start] += line_end
        lines.insert(start + 1, f'trust_level = "trusted"{line_end}')
    return "".join(lines)


class Codex(AgentProvider):
    """Codex (`codex`) provider."""

    name = "codex"
    label = "Codex"
    program = "codex"
    env_var = "SWFACTORY_CODEX"
    trust_id = "trust-codex"

    def home_dir(self, home: Path) -> Path:
        return env_dir("CODEX_HOME") or home / ".codex"

    def has_sessions(self, home: Path, accounts: dict[str, Any] | None = None) -> bool:
        return any(root.is_dir() for root in _limit_roots(home, accounts))

    def _options(self, model: str | None, effort: str | None, settings: Settings,
                 read_only: bool = False) -> list[str]:
        options = ["-m", model] if model else []
        options += ["-c", f'model_reasoning_effort="{effort}"'] if effort else []
        if read_only:
            options += ["-s", "read-only"]
        return options + (settings if isinstance(settings, list) else [])

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None,
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
        return [*self._options(model, effort, settings, read_only=read_only), prompt]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all",
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
        return ["resume", session_id, "-C", cwd, *self._options(model, effort, settings, read_only=read_only), prompt]

    def hook_settings(self, program: list[str], windows: bool, *, state: Path | None = None,
                      cwd: str | None = None, home: Path | None = None) -> list[str]:
        arguments = ["--dangerously-bypass-hook-trust"]
        for event in CODEX_EVENTS:
            arguments += ["-c", f"hooks.{event}=" + _toml([{"hooks": [_codex_hook(program, event, windows)]}])]
        # Codex's sandbox writes only in the worktree; the run's `swfactory` commands and its review report
        # write the main checkout's `.factory/state`.
        return arguments + (["--add-dir", str(state)] if state is not None else [])

    def session_files(self, home: Path, workspace: Path, registered: Sequence[TaskSession],
                      gaps: list[str], *, folders: list[Path] | None = None,
                      index: list[dict[str, Any]] | None = None) -> tuple[list[Path], list[Path]]:
        indexed = build_index(home) if index is None else index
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

    def helper_files(self, run: RunRecord, path: Path) -> tuple[list[Path], list[str]]:
        """Codex child rollouts are not counted: their cumulative counters may include the parent's usage."""
        found = run.get("subagents")
        recorded = [e for e in found if isinstance(e, dict)] if isinstance(found, list) else []
        return [], ["a Codex helper's tokens are not counted"] * len(recorded)

    def trust_files(self, account_homes: list[str]) -> list[Path]:
        homes = [env_dir("CODEX_HOME") or Path.home() / ".codex", *(Path(h) for h in account_homes if h)]
        return list(dict.fromkeys(home / CODEX_FILE for home in homes))

    def trust_key(self, main: Path) -> str:
        """Codex's `project_trust_key`: the canonical path, without Windows' `\\\\?\\` prefix, in lowercase
        on Windows."""
        try:
            text = str(main.resolve())
        except OSError:
            text = str(main)
        if system.WINDOWS:
            text = text.removeprefix("\\\\?\\").lower()
        return text

    def edit_trust(self, text: str | None, key: str, file: Path) -> str | None:
        return set_codex_trust(text, key, file)

    def trust_fix_hint(self, main: Path) -> str:
        return (f'run /factory-init, or add [projects.{_toml_key(self.trust_key(main))}] with trust_level = "trusted" '
                f"to {CODEX_FILE}, or open codex in {main} once and accept the question")

    def limit_sessions(self, home: Path, workspace: Path, accounts: dict[str, Any], since: float,
                       *, task_runs: Sequence[Mapping[str, Any]] = (), attempt: int | str | None = None,
                       review_of: Callable[[Path], str | None] | None = None) -> list[dict[str, Any]]:
        return tail_limit_sessions(self.name, _limit_files(home, workspace, accounts, since),
                                   since, _limit_entry, review_of)

    def limit_window(self, text: str, seen_at: datetime, reported: datetime | None) -> str:
        return text_limit_window(text)

    usage_source = "sessions"

    def local_usage(self, home: Path,
                    accounts: dict[str, Any] | None = None) -> dict[str, dict[str, Any] | None] | None:
        return local_usage(home, accounts)

    def complete_model(self, wanted: str) -> str | None:
        return _gpt_id(wanted)

    repo_settings_file = ".codex/config.toml"
    repo_settings_defaults = {
        "tool_output_token_limit": 12000,
        "model_reasoning_summary": "none",
        "model_verbosity": "low",
    }
    init_templates = {".codex/rules/factory.rules": "codex/factory.rules"}
    installs_first = True
    init_warnings = (
        "Codex asks before approve/reject through .codex/rules/factory.rules (a prompt rule): "
        "it loads only if this project is trusted in Codex",
    )

    def read_repo_settings(self, text: str) -> dict[str, Any]:
        return tomllib.loads(text)

    def plan_install(self, read: Callable[[str], str | None],
                     missing_settings: Mapping[str, Any]) -> RepoPlan:
        if not missing_settings:
            return RepoPlan()
        path = self.repo_settings_file
        lines = "".join(f"{key} = {json.dumps(value)}\n" for key, value in missing_settings.items())
        # Top-level keys go before any table.
        return RepoPlan(
            writes=((path, lines + (read(path) or ""), "quieter, cheaper agent sessions"),),
            warnings=(f"{path} loads only if this project is trusted in Codex",),
        )
