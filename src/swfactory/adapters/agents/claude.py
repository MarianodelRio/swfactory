"""Claude Code provider adapter."""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from swfactory.adapters import hosts
from swfactory.adapters.agents.base import (
    HOOK_TIMEOUT,
    LIMIT_NEWEST,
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
    recent_files,
    tail_limit_sessions,
    text_limit_window,
)
from swfactory.core import system
from swfactory.core.clock import iso
from swfactory.domain.records import RunRecord, TaskSession

CLAUDE_FILE = ".claude.json"

# The events whose hooks we install (what `runs.record_event` understands). PreToolUse is left out on
# purpose: it would cost a process per tool call, and PostToolUse already says "working again".
CLAUDE_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Notification", "PermissionRequest", "Stop",
                 "StopFailure", "SubagentStart", "SubagentStop", "Interrupt", "SessionEnd")
CLAUDE_INTERNAL = ("<task-notification>", "<local-command", "<command-name>")
CLAUDE_USAGE = (("input_tokens", "input"), ("output_tokens", "output"),
                ("cache_read_input_tokens", "cache_read"), ("cache_creation_input_tokens", "cache_creation"))
# Claude's ids: claude-<family>-<major>[-<minor>][-<date>][1m]. Without the `claude-` prefix, only
# these families are completed.
CLAUDE_FAMILIES = ("opus", "sonnet", "haiku", "fable")
CLAUDE_ID = re.compile(r"(?:claude-)?([a-z]+)-(\d+(?:-\d{1,2})*)(-\d{8})?(\[1m\])?")
# Claude Code's aliases (`default` resets to the account's model); each takes a `[1m]` suffix.
CLAUDE_ALIAS = re.compile(r"(?:default|best|fable|opus|sonnet|haiku|opusplan)(?:\[1m\])?")
_subagent_cache: dict[Path, tuple[float, float, dict[str, Any] | None]] = {}


def _claude_id(wanted: str) -> str | None:
    """What the person said as a full Claude id ("Opus 5.5", "opus-5.5" and "claude-opus-5.5" are
    all `claude-opus-5-5`), or None when it is not a family and a version (an alias such as `opus`,
    an older or a cloud provider's id)."""
    said = re.sub(r"[\s._]+", "-", re.sub(r"\s*\[", "[", wanted.strip().lower()))
    if CLAUDE_ALIAS.fullmatch(said):
        return said
    match = CLAUDE_ID.fullmatch(said)
    if match is None or not (said.startswith("claude-") or match[1] in CLAUDE_FAMILIES):
        return None
    return f"claude-{match[1]}-{match[2]}{match[3] or ''}{match[4] or ''}"


def _limit_entry(entry: dict[str, Any]) -> tuple[str, str] | None:
    """("limit"|"activity", text) for an entry that says what the session is doing, else None."""
    kind = entry.get("type")
    message = entry.get("message")
    if kind not in ("user", "assistant") or not isinstance(message, dict) or entry.get("isMeta"):
        return None
    text = content_text(message.get("content"))
    if kind == "assistant":
        if entry.get("isApiErrorMessage"):
            return ("limit" if entry.get("error") == "rate_limit" else "activity"), text
        return None if message.get("model") == "<synthetic>" else ("activity", text)
    if text.startswith(CLAUDE_INTERNAL):
        return None
    return "activity", text


def project_dir(home: Path, workspace: Path) -> Path:
    """Where Claude Code keeps every session run in `workspace`."""
    return home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(workspace))


def session_roots(home: Path, accounts: dict[str, Any] | None = None) -> list[Path]:
    """Every folder Claude Code may keep transcripts in: the default one, each host-managed
    account's and `$CLAUDE_CONFIG_DIR`'s. `accounts` is `hosts.accounts()` if already read."""
    listed = (hosts.accounts() if accounts is None else accounts).get("claude") or {}
    bases = [home / ".claude", *(Path(a["home"]) for a in listed.get("accounts", []) if a.get("home"))]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        bases.append(Path(os.environ["CLAUDE_CONFIG_DIR"]))
    deduped: dict[str, Path] = {}
    for base in bases:
        root = base / "projects"
        deduped.setdefault(system.resolved_key(root), root)
    return list(deduped.values())


def project_dirs(root_dirs: list[Path], workspace: Path) -> list[Path]:
    name = project_dir(Path(), workspace).name
    return [root / name for root in root_dirs]


def _first_timestamp(path: Path) -> str | None:
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                stamp = json.loads(line).get("timestamp")
                if isinstance(stamp, str):
                    return stamp[:19] + "Z"
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _subagent(meta_path: Path) -> dict[str, Any] | None:
    """One subagent from its `.meta.json` and transcript, cached while neither changes."""
    transcript = meta_path.with_name(meta_path.name.removesuffix(".meta.json") + ".jsonl")
    try:
        meta_time = meta_path.stat().st_mtime
        last = transcript.stat().st_mtime if transcript.exists() else meta_time
    except OSError:
        return None
    cached = _subagent_cache.get(meta_path)
    if cached and cached[:2] == (meta_time, last):
        return cached[2]
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = None
    sub = None
    if isinstance(meta, dict):
        finished = bool(meta.get("finished", False))
        sub = {"id": meta_path.name.removesuffix(".meta.json").removeprefix("agent-"),
               "provider": "claude", "type": meta.get("agentType"),
               "label": clean_text(meta.get("description")), "running": not finished,
               "finished": finished, "started": _first_timestamp(transcript), "last_activity": iso(last)}
    if len(_subagent_cache) > system.CACHED_PATHS:
        _subagent_cache.clear()
    _subagent_cache[meta_path] = (meta_time, last, sub)
    return sub


def add_message_usage(usage: dict[str, Any], previous: dict[str, float], into: dict[str, float]) -> None:
    """Add what a Claude message's `usage` says to `into`. A message is written more than once while it
    streams, each time with the totals so far: `previous` (one per message id) keeps what was added, so
    only the growth is."""
    for key, target in CLAUDE_USAGE:
        value = usage.get(key)
        if is_number(value):
            delta = max(0, value - previous.get(target, 0))
            into[target] = into.get(target, 0) + delta
            previous[target] = max(value, previous.get(target, 0))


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


def _claude_hook(program: list[str], event: str, windows: bool) -> dict[str, object]:
    argv = [*program, "agent-event", event]
    # Claude runs a hook command through `sh -c` (macOS, Linux) and, on Windows, through Git Bash
    # when it is installed and PowerShell when not: ask for PowerShell, whose quoting we know.
    hook: dict[str, object] = {"type": "command", "command": system.powershell(argv) if windows else shlex.join(argv),
                               "timeout": HOOK_TIMEOUT}
    if windows:
        hook["shell"] = "powershell"
    return hook


def _claude_data(text: str | None, file: Path) -> dict[str, Any]:
    if text is None or not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise TrustError(f"{file} is not valid JSON ({exc})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("projects", {}), dict):
        raise TrustError(f"{file} has an unexpected shape")
    return data


def _claude_entry(data: dict[str, Any], key: str) -> str | None:
    """The spelling under `projects` that names the repository (any slash, on Windows any case)."""
    return next((k for k in data.get("projects", {}) if system.same_path(k, key)), None)


def _claude_trusted(data: dict[str, Any], key: str) -> bool:
    found = _claude_entry(data, key)
    entry = data["projects"][found] if found is not None else None
    return isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True


def set_claude_trust(text: str | None, key: str, file: Path) -> str | None:
    """`text` (a `.claude.json`) with the repository trusted, or None when it already is. Only that key
    changes: a project entry that is missing is created with nothing else in it."""
    data = _claude_data(text, file)
    if _claude_trusted(data, key):
        return None
    projects = data.setdefault("projects", {})
    found = _claude_entry(data, key) or key
    entry = projects.get(found)
    if entry is None:
        projects[found] = entry = {}
    if not isinstance(entry, dict):
        raise TrustError(f"{file} has an unexpected value for the project {found}")
    entry["hasTrustDialogAccepted"] = True
    ending = "\n" if text and text.endswith("\n") else ""
    new = json.dumps(data, indent=2, ensure_ascii=False)
    try:
        new.encode("utf-8")
    except UnicodeEncodeError:  # half an emoji (a cut prompt in the history) exists only as a \\u escape
        new = json.dumps(data, indent=2)
    return new + ending


class Claude(AgentProvider):
    """Claude Code (`claude`) provider."""

    name = "claude"
    label = "Claude"
    program = "claude"
    env_var = "SWFACTORY_CLAUDE"
    chooses_session_id = True
    supports_mcp = True
    trust_id = "trust-claude"
    requires_trust_dir = True

    def home_dir(self, home: Path) -> Path:
        return home / ".claude"

    def has_sessions(self, home: Path, accounts: dict[str, Any] | None = None) -> bool:
        return any(root.is_dir() for root in session_roots(home, accounts))

    def session_roots(self, home: Path, accounts: dict[str, Any] | None = None) -> list[Path]:
        return session_roots(home, accounts)

    def _read_only_settings(self, settings: Settings) -> str:
        data: dict[str, Any] = {}
        if isinstance(settings, str) and settings.lstrip().startswith("{"):
            try:
                parsed = json.loads(settings)
                if isinstance(parsed, dict):
                    data = parsed
            except json.JSONDecodeError:
                data = {}
        perms = data.setdefault("permissions", {})
        if not isinstance(perms, dict):
            perms = {}
            data["permissions"] = perms
        deny = list(perms.get("deny") or [])
        for rule in ("Edit", "Write", "NotebookEdit"):
            if rule not in deny:
                deny.append(rule)
        perms["deny"] = deny
        allow = list(perms.get("allow") or [])
        for rule in (
            "Bash(swfactory * --json)",
            "Bash(swfactory why*)",
            "Bash(git log*)",
            "Bash(git status*)",
            "Bash(git diff*)",
            "Bash(gh * view*)",
            "Bash(gh * list*)",
        ):
            if rule not in allow:
                allow.append(rule)
        perms["allow"] = allow
        return json.dumps(data, ensure_ascii=False)

    def _options(self, model: str | None, effort: str | None, settings: Settings, mcp: Mcp = "all",
                 cwd: str | Path | None = None, mcp_file: str | Path | None = None,
                 read_only: bool = False) -> list[str]:
        options = ["--model", model] if model else []
        options += ["--effort", effort] if effort else []
        effective_settings = self._read_only_settings(settings) if read_only else settings
        if isinstance(effective_settings, str) and effective_settings:
            options += ["--settings", effective_settings]
        if mcp_file is not None:
            options += ["--strict-mcp-config", "--mcp-config", str(mcp_file)]  # takes several values: see `--` below
        else:
            cfg_json, _ = mcp_config(mcp, cwd)
            if cfg_json is not None:
                options += ["--strict-mcp-config", "--mcp-config", cfg_json]  # takes several values: see `--` below
        return options

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None,
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
        # `--` ends the options, so none of them can take the prompt as its value.
        sid = ["--session-id", session_id] if session_id else []
        return [*sid, *self._options(model, effort, settings, mcp, cwd, mcp_file, read_only=read_only), "--", prompt]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all",
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
        return ["--resume", session_id, *self._options(model, effort, settings, mcp, cwd, mcp_file,
                                                        read_only=read_only), "--", prompt]

    def hook_settings(self, program: list[str], windows: bool, *, state: Path | None = None,
                      cwd: str | None = None, home: Path | None = None) -> str:
        hooks = {event: [{"hooks": [_claude_hook(program, event, windows)]}] for event in CLAUDE_EVENTS}
        return json.dumps({"hooks": hooks}, ensure_ascii=False)

    def warnings(self, mcp: Mcp = "all", cwd: str | Path | None = None) -> list[str]:
        return mcp_config(mcp, cwd)[1] if isinstance(mcp, list) else []

    def session_files(self, home: Path, workspace: Path, registered: Sequence[TaskSession],
                      gaps: list[str], *, folders: list[Path] | None = None,
                      index: list[dict[str, Any]] | None = None) -> tuple[list[Path], list[Path]]:
        folders = session_roots(home) if folders is None else folders
        projects = project_dirs(folders, workspace)
        found_roots: dict[str, Path] = {}
        children: dict[str, Path] = {}
        for project in projects:
            for p in project.glob("*.jsonl"):
                found_roots.setdefault(system.resolved_key(p), p)
            for p in project.glob("*/subagents/*.jsonl"):
                children.setdefault(system.resolved_key(p), p)
        explicit = {s["id"] for s in registered if s["provider"] == "claude"}
        if explicit:
            for path in (p for folder in folders for p in folder.glob("*/*.jsonl")):
                if path.stem in explicit:
                    found_roots.setdefault(system.resolved_key(path), path)
            for path in (p for folder in folders for p in folder.glob("*/*/subagents/*.jsonl")):
                if {path.stem, path.stem.removeprefix("agent-")} & explicit:
                    children.setdefault(system.resolved_key(path), path)
            found = {p.stem for p in (*found_roots.values(), *children.values())} | {
                p.stem.removeprefix("agent-") for p in children.values()}
            for missing in sorted(explicit - found):
                gaps.append(f"registered Claude session {missing} is missing")
        for path in found_roots.values():
            for child in path.parent.glob(f"{path.stem}/subagents/*.jsonl"):
                children.setdefault(system.resolved_key(child), child)
        return sorted(found_roots.values()), sorted(children.values())

    def subagents(self, home: Path, workspace: Path, *, roots: list[Path] | None = None) -> list[dict[str, Any]]:
        """Subagents Claude Code recorded for sessions run in `workspace`."""
        projects = project_dirs(session_roots(home) if roots is None else roots, workspace)
        found = []
        for meta_path in sorted(p for project in projects for session in system.listing(project)[0]
                                for p in system.listing(session / "subagents")[1] if p.name.endswith(".meta.json")):
            sub = _subagent(meta_path)
            if sub:
                found.append(sub)
        return found

    def tokens(self, path: Path) -> dict[str, float]:
        found: dict[str, float] = {}
        seen: dict[str, dict[str, float]] = {}
        for event in jsonl(path):
            message = event.get("message") if isinstance(event, dict) and event.get("type") == "assistant" else None
            usage = message.get("usage") if isinstance(message, dict) else None
            if isinstance(event, dict) and isinstance(message, dict) and isinstance(usage, dict):
                message_id = message.get("id") or event.get("uuid")
                add_message_usage(usage, seen.setdefault(str(message_id), {}) if message_id else {}, found)
        return {"new": found.get("input", 0), "cached": found.get("cache_read", 0),
                "written": found.get("cache_creation", 0), "output": found.get("output", 0)} if found else {}

    def helper_files(self, run: RunRecord, path: Path) -> tuple[list[Path], list[str]]:
        """A Claude run's subagent session files, and the reasons for the recorded subagents without one."""
        folder = path.parent / path.stem / "subagents"
        files = sorted(folder.glob("*.jsonl")) if folder.is_dir() else []
        have = {p.stem.removeprefix("agent-") for p in files}
        found = run.get("subagents")
        recorded = found if isinstance(found, list) else []
        ids = [str(e["id"]).removeprefix("agent-") for e in recorded if isinstance(e, dict) and e.get("id")]
        lost = [i for i in ids if i not in have]
        return files, ["a helper's session was not found"] * len(lost)

    def trust_files(self, account_homes: list[str]) -> list[Path]:
        """Every `.claude.json` a Claude Code started by swfactory may read: the one of this environment
        and the one of each Orca account's home."""
        configured = env_dir("CLAUDE_CONFIG_DIR")
        homes = [configured if configured else Path.home(), *(Path(h) for h in account_homes if h)]
        return list(dict.fromkeys(home / CLAUDE_FILE for home in homes))

    def trust_key(self, main: Path) -> str:
        """Claude names a repository by its absolute path, with forward slashes on every system."""
        return main.as_posix()

    def edit_trust(self, text: str | None, key: str, file: Path) -> str | None:
        return set_claude_trust(text, key, file)

    def trust_fix_hint(self, main: Path) -> str:
        return (f'run /factory-init, or set projects["{self.trust_key(main)}"].hasTrustDialogAccepted to true '
                f"in {CLAUDE_FILE}, or open claude in {main} once and accept the question")

    def limit_sessions(self, home: Path, workspace: Path, accounts: dict[str, Any], since: float,
                       *, task_runs: Sequence[Mapping[str, Any]] = (), attempt: int | str | None = None,
                       review_of: Callable[[Path], str | None] | None = None) -> list[dict[str, Any]]:
        files = [p for folder in project_dirs(session_roots(home, accounts), workspace)
                 for p in system.listing(folder)[1] if p.name.endswith(".jsonl")]
        return tail_limit_sessions(self.name, recent_files(files, since)[:LIMIT_NEWEST],
                                   since, _limit_entry, review_of)

    def limit_window(self, text: str, seen_at: datetime, reported: datetime | None) -> str:
        return text_limit_window(text)

    def complete_model(self, wanted: str) -> str | None:
        return _claude_id(wanted)

    def resolve_unlisted_model(self, wanted: str, effort: str | None,
                               models: list[dict[str, Any]]) -> str | None:
        alias = _claude_id(wanted)
        if alias and CLAUDE_ALIAS.fullmatch(alias):
            return alias  # Claude Code takes its aliases whether or not the catalog lists them
        return None

    repo_settings_file = ".claude/settings.json"
    repo_settings_defaults = {
        "CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION": "false",
        "CLAUDE_CODE_ENABLE_AWAY_SUMMARY": "0",
        "CLAUDE_CODE_DISABLE_AGENT_PROGRESS_SUMMARIES": "1",
        "CLAUDE_CODE_GOAL_CHECKIN_MINUTES": "0",
        "BASH_MAX_OUTPUT_LENGTH": "12000",
    }

    def permission_warnings(self, root: Path, home: Path) -> list[str]:
        """Claude Code settings that skip permission prompts (then approval rests on the skills' rules)."""
        warnings = []
        for path in (root / ".claude/settings.json", root / ".claude/settings.local.json",
                     home / ".claude/settings.json"):
            try:
                mode = json.loads(path.read_text(encoding="utf-8")).get("permissions", {}).get("defaultMode")
            except (OSError, json.JSONDecodeError, AttributeError):
                continue
            if mode == "bypassPermissions":
                warnings.append(f"{path} skips permission prompts: approving then rests only on the skills' rules")
        return warnings

    def read_repo_settings(self, text: str) -> dict[str, Any]:
        current = json.loads(text or "{}").get("env", {})
        if not isinstance(current, dict):
            raise TypeError("env is not an object")
        return current

    def plan_install(self, read: Callable[[str], str | None],
                     missing_settings: Mapping[str, Any]) -> RepoPlan:
        ask_rules = ("Bash(swfactory design approve:*)", "Bash(swfactory design reject:*)")
        path = self.repo_settings_file
        current = read(path)
        try:
            settings = json.loads(current) if current else {}
            ask = settings.setdefault("permissions", {}).setdefault("ask", [])
            if not isinstance(ask, list):
                raise TypeError("permissions.ask is not a list")
        except (json.JSONDecodeError, AttributeError, TypeError) as exc:
            return RepoPlan(
                respect=((path, "not valid settings JSON"),),
                warnings=(f"{path} could not be merged ({exc}): add the 'ask' rules by hand",),
            )
        ask.extend(rule for rule in ask_rules if rule not in ask)
        why = "always ask before approve/reject"
        if missing_settings:
            settings.setdefault("env", {}).update(missing_settings)
            why += "; quieter, cheaper agent sessions"
        return RepoPlan(writes=((path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n", why),))
