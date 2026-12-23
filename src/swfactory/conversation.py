"""Read the recent conversation of one agent run from its own recorded transcript.

Only the run's `transcript_path` is read, never guessed from disk. Tool outputs, thinking, system
and meta entries are left out; every text is masked with `mask_secrets` before it is cut.

Raises FactoryError with:
- conversation_unavailable (EXIT_PRECONDITION): no transcript yet, not a regular `.jsonl` file,
  missing or unreadable. The message never contains the file path.
"""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path
from typing import Any

from swfactory import limits, runs, transcripts
from swfactory.output import EXIT_PRECONDITION, FactoryError, mask_secrets

MAX_BYTES = 256 * 1024
MAX_ENTRIES = 40
MAX_TEXT = 2000
TOOL_TEXT = 200
TEXT_TYPES = ("text", "input_text", "output_text")
CODEX_INTERNAL = ("<environment_context>", "<user_instructions>", "# AGENTS.md instructions")
TOOL_ARG_KEYS = ("command", "cmd", "CommandLine", "file_path", "path", "Path", "file",
                 "notebook_path", "description", "pattern", "query", "url", "prompt", "Prompt", "Action")
USER_REQUEST = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)


def _cut(text: str, limit: int = MAX_TEXT) -> str:
    """Mask the whole text first so a secret spanning the cut is still recognised."""
    masked = mask_secrets(text).strip()
    return masked if len(masked) <= limit else masked[: limit - 1] + "…"


def _arg_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        return " ".join(item for item in value if item).strip()
    return ""


def _tool_arg(args: Any) -> str:
    if isinstance(args, str):
        raw = args.strip()
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
            except (ValueError, RecursionError):
                return raw
            if isinstance(parsed, dict):
                return _tool_arg(parsed)
        return raw
    if not isinstance(args, dict):
        return ""
    for key in TOOL_ARG_KEYS:
        if found := _arg_value(args.get(key)):
            return found
    if isinstance(args.get("action"), dict):
        return _tool_arg(args["action"])
    return ""  # never a value without its name: `password` is what tells that its value is a secret


def _tool_line(name: object, args: Any) -> str:
    """One short masked line: the tool's name and its main argument, never its output."""
    label = str(name or "tool").strip() or "tool"
    arg = _tool_arg(args)
    full = f"{label}: {arg}" if arg else label
    masked = " ".join(mask_secrets(full).split())
    return masked if len(masked) <= TOOL_TEXT else masked[: TOOL_TEXT - 1] + "…"


def _entry(who: str, text: str, at: str | None) -> dict[str, Any]:
    return {"who": who, "text": text, "at": at}


def _claude_entries(item: dict[str, Any]) -> list[dict[str, Any]]:
    kind = item.get("type")
    message = item.get("message")
    if kind not in ("user", "assistant") or not isinstance(message, dict) or item.get("isMeta"):
        return []
    at = item.get("timestamp") if isinstance(item.get("timestamp"), str) else None
    content = message.get("content")
    if kind == "user":
        text = limits.content_text(content)
        if not text.strip() or text.startswith(limits.CLAUDE_INTERNAL):
            return []
        return [_entry("person", _cut(text), at)]
    if message.get("model") == "<synthetic>" and not item.get("isApiErrorMessage"):
        return []
    if isinstance(content, str):
        return [_entry("agent", _cut(content), at)] if content.strip() else []
    if not isinstance(content, list):
        return []
    found: list[dict[str, Any]] = []
    text_parts: list[str] = []

    def flush() -> None:
        if text_parts:
            combined = "\n".join(text_parts)
            text_parts.clear()
            if combined.strip():
                found.append(_entry("agent", _cut(combined), at))

    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type in TEXT_TYPES:
            part = str(block.get("text", ""))
            if part:
                text_parts.append(part)
        elif block_type == "tool_use":
            flush()
            found.append(_entry("tool", _tool_line(block.get("name"), block.get("input")), at))
    flush()
    return found


def _codex_told(item: dict[str, Any]) -> bool:
    """Whether this is one of the events with what was said. Codex writes each message twice, as an event and
    as a `message` for the model (with its own context in it): where there are events, only they count."""
    return _kind(item) in ("user_message", "agent_message")


def _kind(item: dict[str, Any]) -> Any:
    payload = item.get("payload")
    return payload.get("type") if isinstance(payload, dict) else None


def _codex_entries(item: dict[str, Any]) -> list[dict[str, Any]]:
    payload = item.get("payload")
    if not isinstance(payload, dict):
        return []
    at = item.get("timestamp") if isinstance(item.get("timestamp"), str) else None
    kind, role = payload.get("type"), payload.get("role")
    if kind == "user_message":
        text = payload.get("message")
        return [_entry("person", _cut(text), at)] if isinstance(text, str) and text.strip() else []
    if kind in ("agent_message", "error", "stream_error"):
        text = payload.get("message")
        return [_entry("agent", _cut(text), at)] if isinstance(text, str) and text.strip() else []
    if kind == "message" and role in ("user", "assistant"):
        text = limits.content_text(payload.get("content"))
        if not text.strip() or text.startswith(CODEX_INTERNAL):
            return []
        return [_entry("person" if role == "user" else "agent", _cut(text), at)]
    if kind == "function_call":
        return [_entry("tool", _tool_line(payload.get("name"), payload.get("arguments")), at)]
    if kind == "custom_tool_call":
        return [_entry("tool", _tool_line(payload.get("name"), payload.get("input")), at)]
    if kind == "local_shell_call":
        return [_entry("tool", _tool_line(payload.get("name") or "shell", payload.get("action") or payload), at)]
    return []


def _antigravity_entries(item: dict[str, Any]) -> list[dict[str, Any]]:
    kind = item.get("type")
    at = item.get("created_at") if isinstance(item.get("created_at"), str) else None
    content = item.get("content")
    if kind == "USER_INPUT":
        if not isinstance(content, str):
            return []
        match = USER_REQUEST.search(content)
        text = match.group(1) if match else content
        return [_entry("person", _cut(text), at)] if text.strip() else []
    if kind == "PLANNER_RESPONSE":
        found: list[dict[str, Any]] = []
        if isinstance(content, str) and content.strip():
            found.append(_entry("agent", _cut(content), at))
        tool_calls = item.get("tool_calls")
        if isinstance(tool_calls, list):
            for call in tool_calls:
                if isinstance(call, dict):
                    found.append(_entry("tool", _tool_line(call.get("name"), call.get("args")), at))
        return found
    if kind == "ERROR_MESSAGE":
        err = item.get("error")
        return [_entry("agent", _cut(err), at)] if isinstance(err, str) and err.strip() else []
    return []


def _transcript_path(run: runs.Run) -> Path:
    raw = run.get("transcript_path")
    if not isinstance(raw, str) or not raw.strip():
        raise FactoryError("conversation_unavailable", "no conversation transcript is recorded for this run yet",
                           EXIT_PRECONDITION)
    path = Path(raw)
    if path.suffix.lower() != ".jsonl":
        raise FactoryError("conversation_unavailable", "the conversation transcript is not available",
                           EXIT_PRECONDITION)
    try:
        info = path.stat()
    except OSError:
        raise FactoryError("conversation_unavailable", "the conversation transcript is not available",
                           EXIT_PRECONDITION) from None
    if not stat.S_ISREG(info.st_mode):
        raise FactoryError("conversation_unavailable", "the conversation transcript is not available",
                           EXIT_PRECONDITION)
    return path


def tail(run: runs.Run) -> dict[str, Any]:
    """The last entries of `run`'s conversation (oldest first), masked and bounded."""
    path = _transcript_path(run)
    try:
        raw, file_cut = transcripts.read_jsonl(path, MAX_BYTES, tail=True)
    except OSError:
        raise FactoryError("conversation_unavailable", "the conversation transcript cannot be read",
                           EXIT_PRECONDITION) from None
    provider = run.get("provider")
    parse = (_claude_entries if provider == "claude"
             else _codex_entries if provider == "codex"
             else _antigravity_entries if provider == "antigravity"
             else None)
    found: list[dict[str, Any]] = []
    if provider == "codex" and any(_codex_told(item) for item in raw):
        raw = [item for item in raw if _kind(item) != "message"]
    if parse is not None:
        last_error = False
        for item in raw:
            entries = parse(item)
            if not entries:
                continue
            if provider == "antigravity" and item.get("type") == "ERROR_MESSAGE":
                if last_error and found:
                    found[-1] = entries[0]
                else:
                    found.extend(entries)
                last_error = True
            else:
                found.extend(entries)
                last_error = False
    truncated = file_cut or len(found) > MAX_ENTRIES
    return {"run": run["id"], "entries": found[-MAX_ENTRIES:], "truncated": truncated}
