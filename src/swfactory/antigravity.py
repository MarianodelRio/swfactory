"""Antigravity (`agy`) integration: launch settings, hook translation, and approval guard."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

from swfactory import runs, system

HOOK_EVENTS = ("SessionStart", "PreInvocation", "Stop")
HOOK_TIMEOUT = 10
SETTINGS_SUBPATH = Path(".gemini") / "antigravity-cli" / "settings.json"
IDLE_FROM_STATES = ("starting", "working", "waiting")
NON_ACTIVE_STATES = ("authenticating", "idle", "error", "ended")
FORCE_ASK_REASON = "Approving or rejecting a design needs the person's explicit permission."
# Anywhere in the command (a path, `bash -c "..."`, after `&&`): asking once too often is harmless.
DESIGN_DECISION = re.compile(r"swfactory\b.*?\bdesign\s+(?:approve|reject)\b", re.DOTALL | re.IGNORECASE)
TRANSCRIPT_TAIL_BYTES = 64 * 1024


def hooks_dir(state: Path) -> Path:
    return state / "antigravity"


def hooks_file(state: Path) -> Path:
    return hooks_dir(state) / ".agents" / "hooks.json"


def _command(argv: list[str], windows: bool) -> str:
    return subprocess.list2cmdline(argv) if windows else shlex.join(argv)


def hooks_payload(program: list[str], windows: bool) -> dict[str, Any]:
    return {
        "swfactory": {
            event: [{
                "type": "command",
                "command": _command([*program, "agent-event", f"antigravity.{event}"], windows),
                "timeout": HOOK_TIMEOUT,
            }]
            for event in HOOK_EVENTS
        }
    }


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
    from swfactory import limits

    try:
        entries, _ = limits.read_jsonl(Path(transcript_path), TRANSCRIPT_TAIL_BYTES, tail=True)
    except OSError:
        return None
    for entry in reversed(entries):
        if entry.get("type") == "PLANNER_RESPONSE":
            content = entry.get("content")
            if isinstance(content, str) and content.strip():
                return content
    return None


def _translate_title(payload: dict[str, Any], current_state: str | None) -> tuple[str, dict[str, Any]] | None:
    base: dict[str, Any] = {}
    conv_id = payload.get("conversation_id")
    if isinstance(conv_id, str) and conv_id:
        base["session_id"] = conv_id

    if payload.get("tool_confirmation_pending"):
        desired: tuple[str, str, dict[str, Any]] = ("PermissionRequest", "waiting", base)
    else:
        agent_state = str(payload.get("agent_state") or "").strip()
        if agent_state == "idle":
            if not conv_id:  # it has not taken its first prompt yet
                return None
            subagents, tasks = payload.get("subagents"), payload.get("task_count")
            if (isinstance(tasks, int) and tasks > 0) or (isinstance(subagents, list) and any(
                    isinstance(sub, dict) and sub.get("status") == "running" for sub in subagents)):
                agent_state = "working"  # it waits for its subagents or background commands, not for the person
        if agent_state == "idle":
            if (limit_msg := _quota_limit_message(payload.get("quota"))) is not None:
                desired = ("StopFailure", "limited",
                           {**base, "error": "rate_limit", "last_assistant_message": limit_msg})
            elif current_state in IDLE_FROM_STATES:
                desired = ("Stop", "idle", base)
            else:
                return None
        elif agent_state and agent_state not in NON_ACTIVE_STATES:
            desired = ("PreToolUse", "working", base)
        else:
            return None

    mapped_event, desired_state, mapped_payload = desired
    if desired_state == current_state:
        return None
    return mapped_event, mapped_payload


def translate(event: str, payload: dict[str, Any],
              current_state: str | None = None) -> tuple[str, dict[str, Any]] | None:
    """Turn an Antigravity hook or Title payload into `(runs_event, runs_payload)`, or None to ignore."""
    if event == "Title":
        return _translate_title(payload, current_state)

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
        msg = _last_planner_response(base["transcript_path"]) if "transcript_path" in base else None
        return ("Stop", {**base, **({"last_assistant_message": msg} if msg else {})})
    return None


def record_event(root: Path, run_id: str, event: str, payload: dict[str, Any]) -> None:
    """Translate an Antigravity event and record it only when it changes something."""
    current = runs.read(root, run_id)
    if current is None or current.get("status") == "finished":
        return
    translated = translate(event, payload, current.get("agent_state"))
    if translated is None:
        return
    mapped_event, mapped_payload = translated
    runs.record_event(root, run_id, mapped_event, mapped_payload)


def pre_tool_use(payload: dict[str, Any]) -> dict[str, str]:
    """Answer `antigravity.PreToolUse` on stdout: guard `swfactory design approve|reject`."""
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict) or tool_call.get("name") != "run_command":
        return {}
    args = tool_call.get("args")
    command = args.get("CommandLine") if isinstance(args, dict) else None
    if not isinstance(command, str) or not command.strip():
        return {}
    return {"decision": "force_ask", "reason": FORCE_ASK_REASON} if DESIGN_DECISION.search(command) else {}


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
