"""Antigravity (`agy`) provider adapter."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from swfactory.adapters.agents.base import (
    BAD,
    HOOK_TIMEOUT,
    SHARED_DIR,
    AgentProvider,
    EventOutcome,
    Mcp,
    RepoPlan,
    Settings,
    TrustError,
    is_number,
    jsonl,
    jsonl_entries,
    text_limit_window,
)
from swfactory.core import clock, system
from swfactory.core.output import EXIT_USAGE, FactoryError

HOOK_EVENTS = ("SessionStart", "PreInvocation", "Stop")
TOOL_HOOK_EVENTS = ("PreToolUse", "PostToolUse")
QUESTION_TOOL_MATCHER = "ask_question"
PRE_TOOL_MATCHER = f"{QUESTION_TOOL_MATCHER}|run_command"
# What `agy` must have saved in `permissions.allow` for these commands to leave its sandbox without asking.
PERMISSION_RULES = ("command(swfactory)", "command(git add)", "command(git commit)", "command(git switch)")
BYPASS_REASON = "Runs outside Antigravity's sandbox: inside it, git and swfactory cannot write."
BYPASS_GIT = ("add", "commit", "switch")
# Refused anywhere: a second line, an escape, or the quotes PowerShell also reads as quotes.
NEVER_SIMPLE = frozenset("\n\r\\\u2018\u2019\u201a\u201b\u201c\u201d\u201e")
SETTINGS_SUBPATH = Path(".gemini") / "antigravity-cli" / "settings.json"
IDLE_FROM_STATES = ("starting", "working", "waiting")
NON_ACTIVE_STATES = ("authenticating", "idle", "error", "ended")
FORCE_ASK_REASON = "Approving or rejecting a design needs the person's explicit permission."
SEARCH_NOTE = "`rg` may be missing: search with `grep`."
# Anywhere in the command (a path, `bash -c "..."`, after `&&`): asking once too often is harmless.
DESIGN_DECISION = re.compile(r"swfactory\b.*?\bdesign\s+(?:approve|reject)\b", re.DOTALL | re.IGNORECASE)
TRANSCRIPT_TAIL_BYTES = 64 * 1024
ANTIGRAVITY_TOKENS = ("input_tokens", "cache_read_tokens", "output_tokens")
GEMINI_CODENAMES = ("neon", "carbon", "hydrogen")
GEMINI_ID = re.compile(r"gemini-[a-z0-9.]+(?:-[a-z0-9.]+)*")
GEMINI_BARE = re.compile(
    r"(?:(?P<name1>{names})-(?P<ver1>\d+(?:\.\d+)?)|(?P<ver2>\d+(?:\.\d+)?)-(?P<name2>{names}))".format(
        names="|".join(GEMINI_CODENAMES)))


def _gemini_id(wanted: str) -> str | None:
    """What the person said as a Gemini id ("Gemini 4 Neon", "neon 4", "4 neon" are all `gemini-4-neon`),
    or None when it is not a Gemini model."""
    said = re.sub(r"[\s_]+", "-", wanted.strip().lower())
    if GEMINI_ID.fullmatch(said):
        return said
    bare = GEMINI_BARE.fullmatch(said)
    if bare is None:
        return None
    return f"gemini-{bare['ver1'] or bare['ver2']}-{bare['name1'] or bare['name2']}"


def usage_windows(data: Any) -> dict[str, dict[str, Any] | None]:
    """Extract `{session, weekly}` for the Gemini group from `agy usage --json`, tolerating missing fields."""
    empty: dict[str, dict[str, Any] | None] = {"session": None, "weekly": None}
    if not isinstance(data, dict):
        return empty
    command = data.get("command")
    if isinstance(command, dict):
        inner = command.get("data")
        groups = inner.get("groups") if isinstance(inner, dict) else None
    else:
        groups = data.get("groups")
    if not isinstance(groups, list):
        return empty
    gemini = next(
        (g for g in groups if isinstance(g, dict) and isinstance(g.get("name"), str) and "gemini" in g["name"].lower()),
        None,
    )
    if not isinstance(gemini, dict) or not isinstance(gemini.get("buckets"), list):
        return empty
    windows: dict[str, dict[str, Any] | None] = dict(empty)
    mapping = {"5h": "session", "weekly": "weekly"}
    for bucket in gemini["buckets"]:
        if not isinstance(bucket, dict):
            continue
        key = mapping.get(str(bucket.get("window") or ""))
        if not key:
            continue
        remaining = bucket.get("remaining_fraction")
        if not isinstance(remaining, (int, float)) or isinstance(remaining, bool):
            continue
        used_percent = max(0, min(100, round((1.0 - float(remaining)) * 100)))
        reset_time = bucket.get("reset_time")
        resets_at = reset_time.strip() if isinstance(reset_time, str) and reset_time.strip() else None
        windows[key] = {"used_percent": used_percent, "resets_at": resets_at}
    return windows


def usage(row: dict[str, Any], into: dict[str, float]) -> bool:
    """Add the tokens of one `PLANNER_RESPONSE` row to `into`; whether it had any."""
    had = False
    for key in ANTIGRAVITY_TOKENS:
        if is_number(row.get(key)):
            into[key] = into.get(key, 0) + row[key]
            had = True
    return had


def hooks_dir(state: Path) -> Path:
    return state / SHARED_DIR


def hooks_file(state: Path) -> Path:
    return hooks_dir(state) / ".agents" / "hooks.json"


def _command(argv: list[str], windows: bool) -> str:
    return subprocess.list2cmdline(argv) if windows else shlex.join(argv)


def _hook_handler(program: list[str], event: str, windows: bool) -> dict[str, Any]:
    return {
        "type": "command",
        "command": _command([*program, "agent-event", f"antigravity.{event}"], windows),
        "timeout": HOOK_TIMEOUT,
    }


def hooks_payload(program: list[str], windows: bool) -> dict[str, Any]:
    hooks: dict[str, Any] = {
        event: [_hook_handler(program, event, windows)]
        for event in HOOK_EVENTS
    }
    for event in TOOL_HOOK_EVENTS:
        matcher = PRE_TOOL_MATCHER if event == "PreToolUse" else QUESTION_TOOL_MATCHER
        hooks[event] = [{"matcher": matcher, "hooks": [_hook_handler(program, event, windows)]}]
    return {"swfactory": hooks}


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


def is_usage_limit(text: str) -> bool:
    low = text.lower()
    return "quota reached" in low or "resource_exhausted" in low


def _quota_limit_message(quota: Any) -> str | None:
    if not isinstance(quota, dict):
        return None
    exhausted: list[str] = []
    for name, info in quota.items():
        if not (isinstance(name, str) and name.startswith("gemini-") and isinstance(info, dict)):
            continue
        remaining = info.get("remaining_fraction")
        if isinstance(remaining, (int, float)) and not isinstance(remaining, bool) and remaining <= 0:
            reset = info.get("reset_time")
            exhausted.append(reset.strip() if isinstance(reset, str) and reset.strip() else "")
    if not exhausted:
        return None
    latest = max(exhausted)
    return f"Individual quota reached. Resets at {latest}." if latest else "Individual quota reached."


def _last_planner_response(transcript_path: str) -> str | None:
    for entry in reversed(jsonl_entries(Path(transcript_path), TRANSCRIPT_TAIL_BYTES, tail=True)):
        kind = entry.get("type")
        if kind == "USER_INPUT":
            break
        if kind == "PLANNER_RESPONSE":
            content = entry.get("content")
            if isinstance(content, str) and content.strip():
                return content
    return None


def _subagent_status(payload: dict[str, Any], wanted: str) -> bool:
    subagents = payload.get("subagents")
    return isinstance(subagents, list) and any(
        isinstance(sub, dict) and sub.get("status") == wanted for sub in subagents
    )


def _translate_title(payload: dict[str, Any], current_state: str | None,
                     *, transcript_path: str | None = None) -> tuple[str, dict[str, Any]] | None:
    base: dict[str, Any] = {}
    conv_id = payload.get("conversation_id")
    if isinstance(conv_id, str) and conv_id:
        base["session_id"] = conv_id

    agent_state = str(payload.get("agent_state") or "").strip()
    if agent_state == "idle" and (limit_msg := _quota_limit_message(payload.get("quota"))) is not None:
        if not conv_id:
            return None
        desired: tuple[str, str, dict[str, Any]] = (
            "StopFailure", "limited", {**base, "error": "rate_limit", "last_assistant_message": limit_msg},
        )
    elif current_state == "asking":
        # Do not let periodic Title updates (active tool_use, confirmation flags, or idle) clobber "asking".
        return None
    elif payload.get("tool_confirmation_pending") or agent_state == "waiting" or _subagent_status(payload, "waiting"):
        desired = ("PermissionRequest", "waiting", base)
    elif agent_state == "idle":
        if not conv_id:  # it has not taken its first prompt yet
            return None
        tasks = payload.get("task_count")
        if (isinstance(tasks, int) and tasks > 0) or _subagent_status(payload, "running"):
            desired = ("PreToolUse", "working", base)
        elif current_state in IDLE_FROM_STATES:
            msg = _last_planner_response(transcript_path) if transcript_path else None
            stop_payload = {**base, **({"last_assistant_message": msg} if msg else {})}
            desired = ("Stop", "idle", stop_payload)
        else:
            return None
    elif agent_state == "asking":
        desired = ("PreToolUse", "asking", {**base, "tool_name": "ask_question"})
    elif agent_state and agent_state not in NON_ACTIVE_STATES:
        desired = ("PreToolUse", "working", base)
    else:
        return None

    mapped_event, desired_state, mapped_payload = desired
    if desired_state == current_state:
        return None
    return mapped_event, mapped_payload


def translate(event: str, payload: dict[str, Any],
              current_state: str | None = None,
              *, transcript_path: str | None = None,
              pre_tool_response: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]] | None:
    """Turn an Antigravity hook or Title payload into `(runs_event, runs_payload)`, or None to ignore."""
    if event == "Title":
        return _translate_title(payload, current_state, transcript_path=transcript_path)

    conv_id = payload.get("conversationId")
    root_id = payload.get("rootConversationId")
    if isinstance(root_id, str) and root_id and isinstance(conv_id, str) and root_id != conv_id:
        if event == "SessionStart":
            return ("SubagentStart", {"agent_id": conv_id, "agent_type": "subagent"})
        if event == "Stop":
            return ("SubagentStop", {"agent_id": conv_id, "agent_type": "subagent"})
        return None

    base: dict[str, Any] = {}
    if isinstance(conv_id, str) and conv_id:
        base["session_id"] = conv_id
    transcript = payload.get("transcriptPath")
    if isinstance(transcript, str) and transcript:
        base["transcript_path"] = transcript

    if event == "SessionStart":
        return ("SessionStart", base)
    if event == "PreInvocation":
        return ("UserPromptSubmit", base)
    if event == "PreToolUse":
        decision = (pre_tool_response if pre_tool_response is not None else pre_tool_use(payload)).get("decision")
        if decision == "force_ask":
            return ("PermissionRequest", base)
        tool_call = payload.get("toolCall")
        if isinstance(tool_call, dict):
            tool_name = tool_call.get("name")
            if isinstance(tool_name, str) and tool_name:
                base["tool_name"] = tool_name
            tool_args = tool_call.get("args")
            if isinstance(tool_args, dict):
                base["tool_input"] = tool_args
        return ("PreToolUse", base)
    if event == "PostToolUse":
        return ("PostToolUse", base)
    if event == "Stop":
        reason = str(payload.get("terminationReason") or "")
        if reason == "ERROR":
            err = str(payload.get("error") or "").strip()
            if is_usage_limit(err):
                return ("StopFailure", {**base, "error": "rate_limit", "last_assistant_message": err})
            return ("StopFailure", {**base, "error": err or "error"})
        if reason == "USER_CANCELED":
            return ("Interrupt", base)
        if payload.get("fullyIdle") is False:
            return ("PreToolUse", base)
        effective_transcript = base.get("transcript_path") or transcript_path
        msg = _last_planner_response(effective_transcript) if effective_transcript else None
        return ("Stop", {**base, **({"last_assistant_message": msg} if msg else {})})
    return None


def _simple_words(command: str, windows: bool) -> list[str]:
    """The words of `command` when it is surely one simple command, else []. `;`, `|`, `>`... count only
    outside quotes; `$` and backquotes also inside double quotes, where the shell still runs them."""
    if NEVER_SIMPLE.intersection(command):
        return []
    if windows and ("'" in command or "%" in command):  # `cmd` reads neither as POSIX does
        return []
    quote = ""
    for char in command:
        if quote:
            if char == quote:
                quote = ""
            elif quote == '"' and char in "$`":
                return []
        elif char in "\"'":
            quote = char
        elif char in ";&|<>()$`":
            return []
    try:
        return shlex.split(command)
    except ValueError:  # a quote left open
        return []


def _saved_rules() -> list[str]:
    """`permissions.allow` of the person's `agy` settings; empty when it cannot be read."""
    file = Antigravity().permissions_file()
    try:
        return _settings_data(file.read_text(encoding="utf-8"), file)[1]
    except (OSError, UnicodeDecodeError, TrustError):
        return []


def _leaves_sandbox(words: list[str]) -> bool:
    """Whether `words` is only a `swfactory` command or a local git write the person saved an allow rule for."""
    program = words[0] if words else ""
    if program == "swfactory":
        rule = "command(swfactory)"
    elif program == "git" and len(words) > 1 and words[1] in BYPASS_GIT:
        rule = f"command(git {words[1]})"
    else:
        return False
    return rule in _saved_rules()


def pre_tool_use(payload: dict[str, Any], *, launched: bool = False,
                 windows: bool | None = None) -> dict[str, Any]:
    """Answer `antigravity.PreToolUse` on stdout: guard `swfactory design approve|reject` and, for an agent
    swfactory `launched`, run outside the sandbox its simple `swfactory` and git writes that have a saved
    allow rule. Without one the answer is as if there were no bypass, so nobody is asked more than before."""
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict) or tool_call.get("name") != "run_command":
        return {}
    args = tool_call.get("args")
    command = args.get("CommandLine") if isinstance(args, dict) else None
    if not isinstance(command, str) or not command.strip():
        return {}
    is_windows = os.name == "nt" if windows is None else windows
    words = _simple_words(command, is_windows)
    bypass = launched and _leaves_sandbox(words)
    if DESIGN_DECISION.search(command) or (words and DESIGN_DECISION.search(" ".join(words))):
        answer: dict[str, Any] = {"decision": "force_ask", "reason": FORCE_ASK_REASON}
    elif bypass:
        answer = {"decision": "ask", "reason": BYPASS_REASON}
    else:
        return {}
    if bypass:
        answer["overwrite"] = {"BypassSandbox": True}
    return answer


def _settings_data(text: str | None, file: Path) -> tuple[dict[str, Any], list[str]]:
    """`settings.json` and its `permissions.allow`, or TrustError when they cannot be edited safely."""
    try:
        data = json.loads(text) if text and text.strip() else {}
    except ValueError as exc:
        raise TrustError(f"{file} is not valid JSON ({exc})") from exc
    permissions = data.get("permissions", {}) if isinstance(data, dict) else None
    allow = permissions.get("allow", []) if isinstance(permissions, dict) else None
    if not isinstance(allow, list):
        raise TrustError(f"{file} has an unexpected shape")
    return data, allow


class Antigravity(AgentProvider):
    """Antigravity (`agy`) provider."""

    name = "antigravity"
    label = "Antigravity"
    program = "agy"
    env_var = "SWFACTORY_ANTIGRAVITY"
    permission_rules = PERMISSION_RULES

    def permissions_file(self) -> Path:
        return Path.home() / SETTINGS_SUBPATH

    def missing_permissions(self, text: str | None, file: Path) -> list[str]:
        allow = _settings_data(text, file)[1]
        return [rule for rule in PERMISSION_RULES if rule not in allow]

    def add_permissions(self, text: str | None, file: Path) -> str | None:
        data, allow = _settings_data(text, file)
        missing = [rule for rule in PERMISSION_RULES if rule not in allow]
        if not missing:
            return None
        data.setdefault("permissions", {})["allow"] = [*allow, *missing]
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    def home_dir(self, home: Path) -> Path:
        return home / ".gemini" / "antigravity-cli"

    def _read_only_deny(self, cwd: str | Path | None) -> list[str]:
        rules = [f"write_file({cwd})" if cwd else "write_file(*)"]
        rules += [
            "command(git push)", "command(git commit)", "command(git merge)", "command(git rebase)",
            "command(git reset)", "command(git checkout)", "command(git switch)", "command(git worktree)",
            "command(git stash)", "command(orca)", "command(ssh)", "command(docker)", "command(sudo)",
        ]
        return rules

    def _options(self, model: str | None, effort: str | None, settings: Settings,
                 cwd: str | Path | None = None, read_only: bool = False) -> list[str]:
        options = ["--model", model] if model else []
        options += ["--effort", effort] if effort else []  # honoured since agy 1.1.10
        extra = list(settings) if isinstance(settings, list) else []
        if read_only:
            deny_rules = self._read_only_deny(cwd)
            if "--settings" in extra:
                idx = extra.index("--settings")
                if idx + 1 < len(extra):
                    try:
                        parsed = json.loads(extra[idx + 1])
                    except json.JSONDecodeError:
                        parsed = {}
                    if isinstance(parsed, dict):
                        perms = parsed.setdefault("permissions", {})
                        if isinstance(perms, dict):
                            deny = list(perms.get("deny") or [])
                            for rule in deny_rules:
                                if rule not in deny:
                                    deny.append(rule)
                            perms["deny"] = deny
                            extra[idx + 1] = json.dumps(parsed, ensure_ascii=False)
                            return options + extra
            extra += ["--settings", json.dumps({"permissions": {"deny": deny_rules}}, ensure_ascii=False)]
        return options + extra

    def launch_args(self, prompt: str, model: str | None, effort: str | None, session_id: str | None,
                    settings: Settings = None, mcp: Mcp = "all", cwd: str | Path | None = None,
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
        return [*self._options(model, effort, settings, cwd=cwd, read_only=read_only), "--prompt-interactive", prompt]

    def resume_args(self, session_id: str, prompt: str, model: str | None, effort: str | None,
                    cwd: str, settings: Settings = None, mcp: Mcp = "all",
                    mcp_file: str | Path | None = None, prompt_file: str | None = None,
                    read_only: bool = False) -> list[str]:
        return ["--conversation", session_id, *self._options(model, effort, settings, cwd=cwd, read_only=read_only),
                "--prompt-interactive", prompt]

    def prompt_note(self, role: str) -> str | None:
        if role in ("lead", "designer"):
            note = (
                "In Antigravity, run `swfactory`, `git` writes (such as `switch`, `commit`, `push`) and `gh` "
                "outside the sandbox (BypassSandbox: true) from the start: inside it they cannot write to git "
                "or see the project's state."
            )
        elif role == "analyst":
            note = (
                "In Antigravity, run `swfactory` and `gh` outside the sandbox "
                "(BypassSandbox: true) from the start: inside it they cannot see the project's state."
            )
        elif role in ("reviewer", "director"):
            note = (
                "Antigravity: run `swfactory` commands with `BypassSandbox: true`; "
                "read diffs one file at a time (`agy` cuts long output)."
            )
        else:
            return None
        return f"{note} {SEARCH_NOTE}"

    def hook_settings(self, program: list[str], windows: bool, *, state: Path | None = None,
                      cwd: str | None = None, home: Path | None = None) -> list[str]:
        folder = hooks_dir(state) if state is not None else Path("antigravity")
        return launch_settings(program, windows, folder, cwd, home)

    def prepare_launch(self, state: Path, program: list[str], windows: bool) -> None:
        write_hooks(state, program, windows)

    answers_without_run = ("PreToolUse",)  # the design-approval guard answers in any session

    def handle_event(self, event: str, payload: dict[str, Any],
                     *, current_state: str | None = None,
                     transcript_path: str | None = None) -> EventOutcome:
        # The repository's own hook also runs this in the person's sessions, which have no run.
        launched = bool(os.environ.get("SWFACTORY_RUN", "").strip())
        response = pre_tool_use(payload, launched=launched) if event == "PreToolUse" else None
        return EventOutcome(
            response=response,
            record=translate(event, payload, current_state, transcript_path=transcript_path,
                             pre_tool_response=response),
        )

    def tokens(self, path: Path) -> dict[str, float]:
        found: dict[str, float] = {}
        for row in jsonl(path):
            if row is not BAD and isinstance(row, dict) and row.get("type") == "PLANNER_RESPONSE":
                usage(row, found)
        return {"new": found.get("input_tokens", 0), "cached": found.get("cache_read_tokens", 0),
                "written": 0, "output": found.get("output_tokens", 0)} if found else {}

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

    def limit_window(self, text: str, seen_at: datetime, reported: datetime | None) -> str:
        # Antigravity's message does not say which window it is: only the weekly one resets that late.
        if reported and reported - seen_at > timedelta(hours=5):
            return "weekly"
        return text_limit_window(text)

    usage_args = ("usage", "--json")
    usage_source = "agy"

    def usage_windows(self, raw: Any) -> dict[str, dict[str, Any] | None]:
        return usage_windows(raw)

    def accepts_catalog_model(self, model_id: str) -> bool:
        return model_id.startswith("gemini-")

    def complete_model(self, wanted: str) -> str | None:
        return _gemini_id(wanted)

    def resolve_unlisted_model(self, wanted: str, effort: str | None,
                               models: list[dict[str, Any]]) -> str | None:
        """An id with its effort as a suffix (`gemini-4-hydrogen-medium`), which `agy models` lists and
        Orca's catalog does not: passed as given, unless the configured effort is another one (agy
        refuses that pair)."""
        wanted_id = wanted.strip()
        for m in models:
            for e in m["efforts"]:
                if wanted_id.lower() == f"{m['id'].lower()}-{e.lower()}":
                    if effort and effort.lower() != e.lower():
                        raise FactoryError(
                            "effort_conflict", f"the model '{wanted_id}' already sets the effort '{e}', not "
                            f"'{effort}'", EXIT_USAGE, [f"set the model to '{m['id']}' to use the effort"])
                    return wanted_id
        return None

    def plan_install(self, read: Callable[[str], str | None],
                     missing_settings: Mapping[str, Any]) -> RepoPlan:
        hooks_path = ".agents/hooks.json"
        hook_name = "swfactory-approvals"
        hook_entry: dict[str, Any] = {"PreToolUse": [{"matcher": "run_command", "hooks": [
            {"type": "command", "command": "swfactory agent-event antigravity.PreToolUse", "timeout": HOOK_TIMEOUT}]}]}
        current = read(hooks_path)
        try:
            hooks = json.loads(current) if current and current.strip() else {}
            if not isinstance(hooks, dict):
                raise TypeError("the file is not an object")
        except (json.JSONDecodeError, TypeError) as exc:
            return RepoPlan(
                respect=((hooks_path, "not valid hooks JSON"),),
                warnings=(f"{hooks_path} could not be merged ({exc}): add the {hook_name} hook by hand",),
            )
        if hooks.get(hook_name) == hook_entry:
            return RepoPlan()
        hooks[hook_name] = hook_entry
        return RepoPlan(writes=((hooks_path, json.dumps(hooks, indent=2, ensure_ascii=False) + "\n",
                                 "Antigravity asks before approve/reject"),))
