"""Grok Build (`grok`) provider adapter.

Interactive only: `-p` / `--single` bills API credits, so launch arguments never include them.
The global hook file is `hooks/swfactory.json` under `GROK_HOME` or `~/.grok`. Its commands do nothing
unless `SWFACTORY_RUN` is set. There is no per-launch settings flag.
"""

from __future__ import annotations

import copy
import json
import re
import shlex
import threading
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from swfactory.adapters.agents.base import (
    HOOK_TIMEOUT,
    AgentProvider,
    EventOutcome,
    Mcp,
    Settings,
    TrustError,
    env_dir,
    is_number,
    text_limit_window,
)
from swfactory.core import clock, system
from swfactory.core.output import redact_secrets
from swfactory.domain.records import TaskSession

# `grok models`: a bullet line, and the "Default model:" line above the list.
_BULLET = re.compile(r"^\s*([*+-])\s+(\S+)(?:\s+\(default\))?\s*$")
_DEFAULT = re.compile(r"^Default model:\s*(\S+)\s*$")
# A 403 spending limit or a rate limit. Other text is not a usage window.
_LIMIT_MARKS = ("spending-limit", "rate-limit", "rate limit", "status 403")
# The quota: `grok usage` answers only inside Grok, so it is read from the entry Grok logs when it fetches it.
_BILLING = b"billing: fetched credits config"
USAGE_TAIL_BYTES = 1 << 20  # the log only grows; its newest entries are at the end
# The events the board reads. PreToolUse is only the design-approval guard (matcher `Bash`, which also
# matches `run_terminal_command`); the rest carry session, tool, notification and stop facts.
GROK_EVENTS = (
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
    "Notification", "Stop", "StopFailure", "SessionEnd",
)
TRUST_FILE = "trusted_folders.toml"
ASK_REASON = "Approving or rejecting a design needs the person's explicit permission."
_DESIGN = re.compile(r"swfactory\b.*?\bdesign\s+(?:approve|reject)\b", re.DOTALL | re.IGNORECASE)
_RUN_FIELDS = ("session_id", "transcript_path", "source", "tool_name", "tool_input",
               "notification_type", "message", "last_assistant_message")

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


def _log_tail(path: Path) -> bytes:
    """The last `USAGE_TAIL_BYTES` of `path`, or nothing when it cannot be read."""
    try:
        with path.open("rb") as log:
            size = log.seek(0, 2)
            log.seek(max(0, size - USAGE_TAIL_BYTES))
            return log.read()
    except OSError:
        return b""


def usage_from_log(data: bytes, now_ts: float) -> dict[str, dict[str, Any] | None] | None:
    """`{session, weekly}` from the newest billing entry in Grok's log text, or None.

    Grok's subscription has one weekly period (`currentPeriod`) and its `creditUsagePercent`; a period
    that already ended tells nothing about the current one."""
    for line in reversed(data.splitlines()):
        if _BILLING not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        ctx = entry.get("ctx") if isinstance(entry, dict) else None
        config = ctx.get("config") if isinstance(ctx, dict) else None
        if not isinstance(config, dict):
            continue
        used, period = config.get("creditUsagePercent"), config.get("currentPeriod")
        end = clock.parse_time(period.get("end")) if isinstance(period, dict) else None
        if not is_number(used) or end is None or end.timestamp() <= now_ts:
            return None
        clamped = max(0.0, min(100.0, float(used)))
        percent: int | float = int(clamped) if clamped.is_integer() else clamped
        return {"session": None, "weekly": {"used_percent": percent, "resets_at": clock.iso(end.timestamp())}}
    return None


def _updates(folder: Path) -> list[Path]:
    """`updates.jsonl` files in the session folders directly under `folder`."""
    found = []
    for session in system.listing(folder)[0]:
        transcript = session / "updates.jsonl"
        if transcript.is_file():
            found.append(transcript)
    return found


def _quoted(value: str) -> str:
    """A TOML basic string. JSON quoting is the same spelling."""
    return json.dumps(value, ensure_ascii=False)


def _hook_command(program: list[str], event: str, windows: bool) -> str:
    """The hook command: it runs `swfactory agent-event` only inside a swfactory run."""
    argv = [*program, "agent-event", f"grok.{event}"]
    if windows:
        return f"if ($env:SWFACTORY_RUN) {{ {system.powershell(argv)} }}"
    return f'if [ -n "$SWFACTORY_RUN" ]; then {shlex.join(argv)}; fi'


def hook_text(program: list[str], windows: bool) -> str:
    """The global hook file, redacted, with a trailing newline."""
    hooks: dict[str, list[dict[str, Any]]] = {}
    for event in GROK_EVENTS:
        handler = {"type": "command", "command": _hook_command(program, event, windows), "timeout": HOOK_TIMEOUT}
        entry: dict[str, Any] = {"hooks": [handler]}
        if event == "PreToolUse":
            entry = {"matcher": "Bash", **entry}
        hooks[event] = [entry]
    return redact_secrets(json.dumps({"hooks": hooks}, indent=2, ensure_ascii=False) + "\n")


def _text(payload: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _tool_input(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    given = payload.get("tool_input")
    if not isinstance(given, dict):
        given = payload.get("toolInput")
    return given if isinstance(given, dict) else None


def _mapped(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Claude's snake_case keys from a Grok payload (camelCase, with those aliases when Grok sends them)."""
    mapped: dict[str, Any] = {}
    if (sid := _text(payload, "session_id", "sessionId")):
        mapped["session_id"] = sid
    if (path := _text(payload, "transcript_path", "transcriptPath")):
        mapped["transcript_path"] = path
    if (source := _text(payload, "source")):
        mapped["source"] = source
    if (tool := _text(payload, "tool_name", "toolName")):
        mapped["tool_name"] = tool
    if (given := _tool_input(payload)) is not None:
        mapped["tool_input"] = given
    if (kind := _text(payload, "notification_type", "notificationType")):
        mapped["notification_type"] = kind
    if (message := _text(payload, "message")):
        mapped["message"] = message
    if (last := _text(payload, "last_assistant_message", "lastAssistantMessage")):
        mapped["last_assistant_message"] = last
    return {key: mapped[key] for key in _RUN_FIELDS if key in mapped}


def _command_text(payload: Mapping[str, Any]) -> str | None:
    given = _tool_input(payload)
    if given is None:
        return None
    command = given.get("command")
    if not isinstance(command, str):
        command = given.get("CommandLine")
    return command if isinstance(command, str) else None


def _folders(text: str | None, file: Path) -> dict[str, Any]:
    try:
        data = tomllib.loads(text or "")
    except tomllib.TOMLDecodeError as exc:
        raise TrustError(f"{file} is not valid TOML ({exc})") from exc
    if not isinstance(data.get("folders", {}), dict):
        raise TrustError(f"{file} has an unexpected shape")
    return data


def _folder_key(data: Mapping[str, Any], key: str) -> str | None:
    folders = data.get("folders", {})
    return next((name for name in folders if isinstance(name, str) and system.same_path(name, key)), None)


def _already_trusted(data: Mapping[str, Any], key: str) -> bool:
    found = _folder_key(data, key)
    entry = data.get("folders", {}).get(found) if found is not None else None
    return isinstance(entry, dict) and entry.get("trusted") is True


def _set_trusted(body: str, found: str, file: Path, line_end: str) -> str:
    spellings = {f"[folders.{_quoted(found)}]"}
    if "'" not in found:
        spellings.add(f"[folders.'{found}']")
    lines = body.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) for spelling in spellings
                  if line.strip().startswith(spelling) and line.strip()[len(spelling):].lstrip()[:1] in ("", "#")),
                 None)
    if start is None:
        raise TrustError(f"{file} writes the folder {found} in a form that is not edited safely")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    level = next((i for i in range(start + 1, end) if re.match(r"\s*trusted\s*=", lines[i])), None)
    if level is not None:
        own = "\r\n" if lines[level].endswith("\r\n") else "\n" if lines[level].endswith("\n") else line_end
        lines[level] = f"trusted = true{own}"
    else:
        if not lines[start].endswith("\n"):
            lines[start] += line_end
        lines.insert(start + 1, f"trusted = true{line_end}")
    return "".join(lines)


def set_grok_trust(text: str | None, key: str, file: Path) -> str | None:
    """`text` (`trusted_folders.toml`) with `key` trusted, or None when it already is.

    Only that folder's `trusted` flag changes. A missing table is appended; the rest of the file stays."""
    data = _folders(text, file)
    if _already_trusted(data, key):
        return None
    body = text or ""
    line_end = "\r\n" if "\r\n" in body else "\n"
    expected = copy.deepcopy(data)
    found = _folder_key(data, key)
    if found is None:
        sep = ("" if body.endswith(("\n", "\r")) else line_end) + line_end if body.strip() else ""
        new = f"{body}{sep}[folders.{_quoted(key)}]{line_end}trusted = true{line_end}"
        name = key
    else:
        new = _set_trusted(body, found, file, line_end)
        name = found
    entry = expected.setdefault("folders", {}).setdefault(name, {})
    if not isinstance(entry, dict):
        raise TrustError(f"{file} has an unexpected value for the folder {name}")
    entry["trusted"] = True
    if _folders(new, file) != expected:
        raise TrustError(f"{file} could not be edited safely")
    return new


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
    usage_source = "log"
    trust_id = "trust-grok"
    answers_without_run = ("PreToolUse",)  # the design-approval guard answers even when the run is already gone

    def home_dir(self, home: Path) -> Path:
        return env_dir("GROK_HOME") or home / ".grok"

    def has_sessions(self, home: Path, accounts: dict[str, Any] | None = None) -> bool:
        return (self.home_dir(home) / "sessions").is_dir()

    def session_roots(self, home: Path, accounts: dict[str, Any] | None = None) -> list[Path]:
        return [self.home_dir(home) / "sessions"]

    def _options(self, model: str | None, effort: str | None, cwd: str | Path | None,
                 read_only: bool = False) -> list[str]:
        options = ["--model", model] if model else []
        options += ["--reasoning-effort", effort] if effort else []
        if cwd is not None:
            options += ["--cwd", str(cwd), "--trust"]
        if read_only:
            rules = [
                f"Edit({cwd}/**)" if cwd is not None else "Edit(**)",
                "Bash(git push *)", "Bash(git commit *)", "Bash(git merge *)", "Bash(git rebase *)",
                "Bash(git reset *)", "Bash(git checkout *)", "Bash(git switch *)", "Bash(git worktree *)",
                "Bash(git stash *)", "Bash(orca *)", "Bash(ssh *)", "Bash(docker *)", "Bash(sudo *)",
            ]
            for rule in dict.fromkeys(rules):
                options += ["--deny", rule]
        return options

    def _prompt(self, prompt: str, prompt_file: str | None) -> list[str]:
        if prompt_file:
            return ["--prompt-file", prompt_file]
        return ["--", prompt]

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None,
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
        sid = ["-s", session_id] if session_id else []
        return [*sid, *self._options(model, effort, cwd, read_only=read_only), *self._prompt(prompt, prompt_file)]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all",
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
        return ["--resume", session_id, *self._options(model, effort, cwd, read_only=read_only),
                *self._prompt(prompt, prompt_file)]

    def _hook_file(self, home: Path | None) -> Path:
        return self.home_dir(home or Path.home()) / "hooks" / "swfactory.json"

    def install_hooks(self, program: list[str], windows: bool, *, home: Path | None = None) -> Path | None:
        path = self._hook_file(home)
        text = hook_text(program, windows)
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            current = None
        if current == text:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        system.write_atomic(path, text)
        return path

    def prepare_launch(self, state: Path, program: list[str], windows: bool) -> None:
        self.install_hooks(program, windows)

    def hook_status(self, program: list[str], windows: bool, *, home: Path | None = None) -> dict[str, Any]:
        path = self._hook_file(home)
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            current = None
        return {"path": str(path), "present": current is not None, "current": current == hook_text(program, windows)}

    def handle_event(self, event: str, payload: dict[str, Any],
                     *, current_state: str | None = None,
                     transcript_path: str | None = None) -> EventOutcome:
        mapped = _mapped(payload)
        if event == "StopFailure":
            error = _text(payload, "error") or ""
            details = _text(payload, "error_details", "errorDetails") or ""
            blob = f"{error}\n{details}\n{mapped.get('last_assistant_message', '')}".lower()
            if error != "rate_limit" and any(mark in blob for mark in _LIMIT_MARKS):
                error = "rate_limit"
            failure: dict[str, Any] = {key: mapped[key] for key in ("session_id", "transcript_path") if key in mapped}
            failure["error"] = error or "unknown"
            shown = details or mapped.get("last_assistant_message")
            if isinstance(shown, str) and shown:
                failure["last_assistant_message"] = shown
            return EventOutcome(record=("StopFailure", failure))
        if event == "PreToolUse":
            command = _command_text(payload)
            if command and _DESIGN.search(command):
                kept: dict[str, Any] = {key: mapped[key] for key in ("session_id", "transcript_path") if key in mapped}
                return EventOutcome(response={"decision": "ask", "reason": ASK_REASON},
                                    record=("PermissionRequest", kept))
        return EventOutcome(record=(event, mapped))

    def trust_files(self, account_homes: list[str]) -> list[Path]:
        homes = [self.home_dir(Path.home()), *(Path(h) for h in account_homes if h)]
        return list(dict.fromkeys(home / TRUST_FILE for home in homes))

    def trust_key(self, main: Path) -> str:
        try:
            return str(main.resolve())
        except OSError:
            return str(main)

    def edit_trust(self, text: str | None, key: str, file: Path) -> str | None:
        return set_grok_trust(text, key, file)

    def trust_fix_hint(self, main: Path) -> str:
        file = self.home_dir(Path.home()) / TRUST_FILE
        return (f"run /factory-init, or add [folders.{_quoted(self.trust_key(main))}] trusted = true to {file}")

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

    def local_usage(self, home: Path, accounts: dict[str, Any] | None = None) -> dict[str, Any] | None:
        return usage_from_log(_log_tail(self.home_dir(home) / "logs" / "unified.jsonl"), time.time())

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
