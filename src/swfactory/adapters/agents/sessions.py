"""What each agent's session files say, read in full for `swfactory improve extract`.

Every field is read defensively: a key that is missing or differently shaped is a coverage gap, never
assumed to be zero.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

from swfactory.adapters.agents import antigravity as antigravity_adapter
from swfactory.adapters.agents import base
from swfactory.adapters.agents import claude as claude_adapter
from swfactory.adapters.agents.base import BAD, jsonl
from swfactory.core import clock
from swfactory.core.output import redact_secrets
from swfactory.domain.records import RunRecord, TaskSession

REPEATED_LIMIT = 20
PROMPT_CHARS = 200
LEADING_IDS = 3  # messages that identify a transcript's start; a resumed session copies them
FACTORY_PREFIXES = (".claude/skills/", ".agents/skills/", ".factory/")
FACTORY_FILES = ("AGENTS.md", "docs/conventions.md")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SWFACTORY_COMMAND = re.compile(r"\bswfactory\s+([a-z][a-z-]*(?:\s+[a-z][a-z-]*)?)")
ERROR_CODE = re.compile(r'"code":\s*"([a-z][a-z_]*)"|\berror \(([a-z][a-z_]*)\)')
SLASH_COMMAND = re.compile(r"<command-name>/?([\w:.-]+)</command-name>")
PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.MULTILINE)
SKILL_FILE = re.compile(r"skills/([\w-]+)/SKILL\.md")


# --- shared ---------------------------------------------------------------------------------------


@dataclass
class Tally:
    """What the Claude, Antigravity and Grok transcripts of one report accumulate. A resumed session repeats what it
    continues, so `seen_tools`, `seen_usage` and `pending` can be shared between tallies; `damaged` collects gaps."""
    damaged: list[str]
    tool_calls: Counter[str] = field(default_factory=Counter)
    command_counts: Counter[str] = field(default_factory=Counter)
    command_failures: Counter[str] = field(default_factory=Counter)
    raw_calls: Counter[str] = field(default_factory=Counter)
    seen_tools: set[tuple[str, str]] = field(default_factory=set)
    seen_usage: dict[tuple[str, str], dict[str, float]] = field(default_factory=dict)
    pending: dict[str, str] = field(default_factory=dict)
    errors: dict[str, Counter[str]] = field(default_factory=dict)
    ambiguous: dict[str, Counter[str]] = field(default_factory=dict)
    unknown_results: int = 0


def repeated_failing(counts: Counter[str], failures: Counter[str]) -> list[dict[str, Any]]:
    keys = {c for c, n in counts.items() if n >= 2} | set(failures)
    triples = sorted(((c, counts.get(c, 0), failures.get(c, 0)) for c in keys), key=lambda t: (-t[2], -t[1]))
    return [{"command": c, "count": count, "failures": fails} for c, count, fails in triples[:REPEATED_LIMIT]]


def _note_errors(command: str, text: Any, errors: dict[str, Counter[str]],
                 ambiguous: dict[str, Counter[str]]) -> None:
    """Count the error codes in a command's result under the swfactory command it ran. A compound
    command that calls several different ones does not say which failed: its codes go to `ambiguous`,
    under the names of all of them, never to one of them."""
    names = {" ".join(m[1].split()) for m in SWFACTORY_COMMAND.finditer(command)}
    if not names or not isinstance(text, str) or not ('"code":' in text or "error (" in text):
        return  # both ERROR_CODE alternatives need one of these literals
    found = errors if len(names) == 1 else ambiguous
    key = next(iter(names)) if len(names) == 1 else " | ".join(sorted(names))
    for code in {m[1] or m[2] for m in ERROR_CODE.finditer(text)}:
        found.setdefault(key, Counter())[code] += 1


def _prompt(text: str) -> str:
    return " ".join(redact_secrets(text).split())[:PROMPT_CHARS]


def _events(path: Path, skip: int = 0) -> Iterator[dict[str, Any]]:
    """The JSON objects of a transcript, after its first `skip` lines; malformed lines and an unreadable
    file give nothing."""
    try:
        stream = jsonl(path)
    except OSError:
        return
    yield from (e for e in islice(stream, skip, None) if isinstance(e, dict))


# --- Antigravity sessions --------------------------------------------------------------------------


def antigravity_transcript_path(run: RunRecord, gaps: list[str]) -> Path | None:
    if not isinstance(raw := run.get("transcript_path"), str) or not raw.strip():
        gaps.append(f"Antigravity run {run.get('id')} has no transcript recorded; its session is not included")
        return None
    return full if (full := Path(raw).with_name("transcript_full.jsonl")).is_file() else Path(raw)


def parse_antigravity_run(run: RunRecord, path: Path, tally: Tally, tokens: dict[str, float],
                           models: Counter[str], gaps: list[str]) -> dict[str, Any] | None:
    try:
        rows = list(jsonl(path))
    except OSError:
        gaps.append(f"Antigravity transcript of run {run.get('id')} cannot be read; its session is not included")
        return None
    start = end = prompt = None
    calls: list[str | None] = []
    subagents = pending = 0
    cut = had_tokens = False

    def unanswered() -> int:
        lost = sum(1 for cmd in calls if cmd)
        tally.command_counts.update(cmd for cmd in calls if cmd)
        calls.clear()
        return lost

    for row in rows:
        if row is BAD:
            gaps.append(f"malformed line in Antigravity transcript of run {run.get('id')}")
        if row is BAD or not isinstance(row, dict):
            continue
        if isinstance(row.get("created_at"), str):
            start, end = start or row["created_at"], row["created_at"]
        kind = row.get("type")
        if kind == "USER_INPUT" and prompt is None and isinstance(row.get("content"), str):
            prompt = _prompt(row["content"])
        if kind == "GENERIC" and calls:
            if command := calls.pop(0):
                tally.command_counts[command] += 1
                code = row.get("exit_code")
                if type(code) is int and code != 0:
                    tally.command_failures[command] += 1
                elif type(code) is not int:
                    tally.unknown_results += 1
                _note_errors(command, row.get("content"), tally.errors, tally.ambiguous)
            continue
        pending += unanswered()
        if kind != "PLANNER_RESPONSE":
            continue
        cut = cut or bool(row.get("truncated_fields"))
        had_tokens = antigravity_adapter.usage(row, tokens) or had_tokens
        if isinstance(row.get("model"), str):
            models[row["model"]] += 1
        for call in (c for c in (row["tool_calls"] if isinstance(row.get("tool_calls"), list) else [])
                     if isinstance(c, dict)):
            name = str(call.get("name") or "unknown")
            tally.tool_calls[name] += 1
            subagents += name == "invoke_subagent"
            line = call["args"].get("CommandLine") if isinstance(call.get("args"), dict) else None
            calls.append(redact_secrets(line) if name == "run_command" and isinstance(line, str) else None)
    pending += unanswered()
    if path.name != "transcript_full.jsonl" and cut:
        gaps.append(f"no transcript_full.jsonl beside the transcript of run {run.get('id')}; "
                    "its tool arguments (commands) are cut")
    if not had_tokens:
        gaps.append(f"no token fields found in the Antigravity transcript of run {run.get('id')}")
    return {"start": start, "end": end, "subagents": subagents, "prompt": prompt, "pending": pending}


def antigravity_evidence(task_runs: list[RunRecord], gaps: list[str]) -> dict[str, Any]:
    """The Antigravity sessions of a task, from the `transcript_path` of its run records."""
    chosen: dict[Path, RunRecord] = {}
    for run in task_runs:
        if run.get("provider") == "antigravity" and (path := antigravity_transcript_path(run, gaps)):
            chosen.setdefault(path, run)
    tally = Tally(damaged=gaps)
    tokens: dict[str, float] = {}
    models: Counter[str] = Counter()
    subagents = pending = 0
    sources: list[dict[str, Any]] = []
    for path, run in chosen.items():
        if parsed := parse_antigravity_run(run, path, tally, tokens, models, gaps):
            subagents += parsed["subagents"]
            pending += parsed["pending"]
            role = "review" if run.get("role") == "reviewer" else run.get("role")
            sources.append({"path": str(path), "id": run.get("session_id") or run.get("id"), "parent": None,
                            "start": parsed["start"], "end": parsed["end"], "role": role or "unknown",
                            "attribution": "run_record", "run": run.get("id")})
    if pending:
        gaps.append(f"{pending} Antigravity commands have no recorded result")
    failures, total = sum(tally.command_failures.values()), sum(tally.command_counts.values())
    return {
        "command_outcomes": {"success": total - pending - failures - tally.unknown_results, "failure": failures,
                             "unknown": tally.unknown_results, "pending": pending},
        "sources": sources,
        "swfactory_errors": {c: dict(codes) for c, codes in tally.errors.items()} if sources else None,
        "swfactory_errors_ambiguous": {c: dict(codes) for c, codes in tally.ambiguous.items()} if sources else None,
        "sessions": len(sources), "tool_calls": dict(tally.tool_calls),
        "repeated_failing_commands": repeated_failing(tally.command_counts, tally.command_failures),
        "tokens": {**tokens, "models": dict(models),
                   "scope": "summed over the model responses of the runs' transcripts"} if tokens else {},
        "subagents": subagents,  # `invoke_subagent` calls
    }


# --- Grok sessions --------------------------------------------------------------------------------


_GROK_TOKENS = (
    ("inputTokens", "input_tokens"),  # includes cached tokens
    ("cachedReadTokens", "cache_read_tokens"),
    ("cacheCreationTokens", "cache_creation_tokens"),
    ("outputTokens", "output_tokens"),
)
_TERMINAL_TOOL = "run_terminal_command"


def _grok_root() -> Path:
    return base.env_dir("GROK_HOME") or Path.home() / ".grok"


def grok_transcript_path(run: RunRecord, gaps: list[str]) -> Path | None:
    """`updates.jsonl` for a run: `~/.grok/sessions/<url-encoded cwd>/<session id>/` (or `$GROK_HOME`)."""
    session_id, cwd = run.get("session_id"), run.get("cwd")
    if not isinstance(session_id, str) or not session_id.strip() or not isinstance(cwd, str) or not cwd.strip():
        gaps.append(f"Grok run {run.get('id')} has no session recorded; its session is not included")
        return None
    path = _grok_root() / "sessions" / quote(cwd, safe="") / session_id / "updates.jsonl"
    if not path.is_file():
        gaps.append(f"Grok transcript of run {run.get('id')} cannot be read; its session is not included")
        return None
    return path


def _grok_stamp(event: dict[str, Any]) -> str | None:
    ts = event.get("timestamp")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or ts < 0:
        return None
    try:
        return clock.iso(ts)
    except (OverflowError, OSError, ValueError):
        return None


def _grok_tool_name(update: dict[str, Any]) -> str | None:
    meta = update.get("_meta")
    tool = meta.get("x.ai/tool") if isinstance(meta, dict) else None
    name = tool.get("name") if isinstance(tool, dict) else None
    if isinstance(name, str) and name.strip():
        return name
    title = update.get("title")
    if update.get("sessionUpdate") == "tool_call" and isinstance(title, str) and title.strip():
        return title
    return None


def _grok_command(raw: Any) -> str | None:
    command = raw.get("command") if isinstance(raw, dict) else None
    return command if isinstance(command, str) and command.strip() else None


def _grok_text(value: Any) -> str | None:
    """A result string, or Grok's `output` list of byte values, as text."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(type(item) is int and 0 <= item <= 255 for item in value):
        return bytes(cast(list[int], value)).decode("utf-8", "replace")
    return None


def _grok_result_text(update: dict[str, Any]) -> str:
    parts: list[str] = []
    content = update.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            inner = block.get("content")
            text = inner.get("text") if isinstance(inner, dict) else None
            if not isinstance(text, str):
                text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    elif isinstance(content, str):
        parts.append(content)
    if parts:
        return "\n".join(parts)
    raw = update.get("rawOutput")
    if isinstance(raw, dict):
        for key in ("output_for_prompt", "output"):
            if text := _grok_text(raw.get(key)):
                return text
    return ""


def _grok_prompt(update: dict[str, Any]) -> str | None:
    content = update.get("content")
    if isinstance(content, dict):
        text = content.get("text")
        return text if isinstance(text, str) else None
    return content if isinstance(content, str) else None


def _grok_tokens(path: Path, tokens: dict[str, float], models: Counter[str]) -> bool:
    """Add the session totals from `usage.json` beside `path`. Whether any token field was a number."""
    try:
        data = json.loads(path.with_name("usage.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return False
    session = data.get("session") if isinstance(data, dict) else None
    if not isinstance(session, dict):
        return False
    had = False
    for source, dest in _GROK_TOKENS:
        value = session.get(source)
        if base.is_number(value):
            tokens[dest] = tokens.get(dest, 0) + value
            had = True
    usage = session.get("modelUsage")
    if isinstance(usage, dict):
        for model, row in usage.items():
            if not isinstance(model, str) or not model:
                continue
            calls = row.get("modelCalls") if isinstance(row, dict) else None
            models[model] += calls if type(calls) is int and calls >= 0 else 1
    elif isinstance(session.get("primaryModelId"), str) and session["primaryModelId"]:
        models[session["primaryModelId"]] += 1
    return had


def _count_grok_command(update: dict[str, Any], command: str, tally: Tally) -> None:
    tally.command_counts[command] += 1
    raw = update.get("rawOutput")
    code = raw.get("exit_code") if isinstance(raw, dict) else None
    if type(code) is int and code != 0:
        tally.command_failures[command] += 1
    elif type(code) is not int:
        tally.unknown_results += 1
    _note_errors(command, _grok_result_text(update), tally.errors, tally.ambiguous)


def parse_grok_run(run: RunRecord, path: Path, tally: Tally, tokens: dict[str, float],
                   models: Counter[str], gaps: list[str]) -> dict[str, Any] | None:
    try:
        rows = list(jsonl(path))
    except OSError:
        gaps.append(f"Grok transcript of run {run.get('id')} cannot be read; its session is not included")
        return None
    start = end = prompt = None
    pending_cmds: dict[str, str] = {}
    finished: set[str] = set()
    if not _grok_tokens(path, tokens, models):
        gaps.append(f"no token fields found in the Grok session of run {run.get('id')}")
    for row in rows:
        if row is BAD:
            gaps.append(f"malformed line in Grok transcript of run {run.get('id')}")
        if row is BAD or not isinstance(row, dict):
            continue
        if stamp := _grok_stamp(row):
            start, end = start or stamp, stamp
        params = row.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict):
            continue
        kind = update.get("sessionUpdate")
        if kind == "user_message_chunk" and prompt is None and (text := _grok_prompt(update)):
            if text.strip():
                prompt = _prompt(text)
            continue
        if kind == "tool_call":
            name = _grok_tool_name(update) or "unknown"
            tally.tool_calls[name] += 1
            tool_id = update.get("toolCallId")
            if name == _TERMINAL_TOOL and (line := _grok_command(update.get("rawInput"))):
                command = redact_secrets(line)
                if isinstance(tool_id, str) and tool_id:
                    pending_cmds[tool_id] = command
                else:
                    tally.command_counts[command] += 1
                    tally.unknown_results += 1
            continue
        if kind != "tool_call_update" or not isinstance(update.get("status"), str) or not update["status"]:
            continue
        tool_id = update.get("toolCallId")
        if isinstance(tool_id, str) and tool_id in finished:
            continue
        matched = pending_cmds.pop(tool_id, None) if isinstance(tool_id, str) else None
        if matched is None and (line := _grok_command(update.get("rawOutput"))):
            matched = redact_secrets(line)
        if isinstance(tool_id, str) and tool_id:
            finished.add(tool_id)
        if matched:
            _count_grok_command(update, matched, tally)
    pending = len(pending_cmds)
    for command in pending_cmds.values():
        tally.command_counts[command] += 1
    return {"start": start, "end": end, "subagents": 0, "prompt": prompt, "pending": pending}


def grok_evidence(task_runs: list[RunRecord], gaps: list[str]) -> dict[str, Any]:
    """The Grok sessions of a task, from the session folder its run records name."""
    chosen: dict[Path, RunRecord] = {}
    for run in task_runs:
        if run.get("provider") == "grok" and (path := grok_transcript_path(run, gaps)):
            chosen.setdefault(path, run)
    tally = Tally(damaged=gaps)
    tokens: dict[str, float] = {}
    models: Counter[str] = Counter()
    subagents = pending = 0
    sources: list[dict[str, Any]] = []
    for path, run in chosen.items():
        if parsed := parse_grok_run(run, path, tally, tokens, models, gaps):
            subagents += parsed["subagents"]
            pending += parsed["pending"]
            role = "review" if run.get("role") == "reviewer" else run.get("role")
            sources.append({"path": str(path), "id": run.get("session_id") or run.get("id"), "parent": None,
                            "start": parsed["start"], "end": parsed["end"], "role": role or "unknown",
                            "attribution": "run_record", "run": run.get("id")})
    if pending:
        gaps.append(f"{pending} Grok commands have no recorded result")
    failures, total = sum(tally.command_failures.values()), sum(tally.command_counts.values())
    return {
        "command_outcomes": {"success": total - pending - failures - tally.unknown_results, "failure": failures,
                             "unknown": tally.unknown_results, "pending": pending},
        "sources": sources,
        "swfactory_errors": {c: dict(codes) for c, codes in tally.errors.items()} if sources else None,
        "swfactory_errors_ambiguous": {c: dict(codes) for c, codes in tally.ambiguous.items()} if sources else None,
        "sessions": len(sources), "tool_calls": dict(tally.tool_calls),
        "repeated_failing_commands": repeated_failing(tally.command_counts, tally.command_failures),
        "tokens": {**tokens, "models": dict(models),
                   "scope": "summed from each run's usage.json; input_tokens includes cached tokens"} if tokens else {},
        "subagents": subagents,
    }


# --- Claude Code sessions --------------------------------------------------------------------------


def _summarize_claude_tokens(
    total_files: int, root_costs: dict[Path, dict[str, Any]], origin: dict[Path, Path],
    facts: dict[Path, dict[str, Any]], usage_only: dict[str, float], files_usage_only: int,
    root_cost_files: int, child_costs: list[dict[str, Any]], gaps: list[str],
) -> dict[str, Any]:
    cost: dict[str, Any] = {"cost_usd": 0.0, "models": {}}
    for path in max_chain_costs({p: c["cost_usd"] for p, c in root_costs.items()}, origin, facts, gaps):
        file_cost = root_costs[path]
        cost["cost_usd"] += file_cost["cost_usd"]
        for model, values in file_cost["models"].items():
            target = cost["models"].setdefault(model, {})
            for key, value in values.items():
                target[key] = target.get(key, 0) + value

    files_with_cost_state = total_files - files_usage_only
    if total_files and files_usage_only:
        if files_with_cost_state:
            gaps.append(
                f"{files_usage_only} of {files_with_cost_state + files_usage_only} Claude session/subagent files "
                "have no cost-state entry; their usage is reported separately under tokens.usage_only_tokens and "
                "is not included in tokens.cost_usd"
            )
        else:
            gaps.append(
                "no cost-state entry in Claude sessions for this task; tokens are summed from per-message usage"
            )

    if root_cost_files:
        tokens: dict[str, Any] = {**cost, "files_with_cost_state": files_with_cost_state}
        if files_usage_only:
            tokens["files_usage_only"] = files_usage_only
            tokens["usage_only_tokens"] = usage_only
    else:
        tokens = {"estimated_from_usage": True, **usage_only}
    if child_costs:
        tokens["subagent_cost_states"] = child_costs
    tokens["scope"] = "reported root-session totals; not a complete provider bill"
    return tokens


def claude_evidence(home: Path, workspace: Path, gaps: list[str],
                     registered: Sequence[TaskSession], folders: list[Path]) -> dict[str, Any]:
    roots, subagent_list = claude_adapter.Claude().session_files(home, workspace, registered, gaps, folders=folders)
    subagent_files = set(subagent_list)

    tally = Tally(damaged=[])
    tool_calls, command_counts, command_failures = tally.tool_calls, tally.command_counts, tally.command_failures
    raw_calls, pending, damaged, errors = tally.raw_calls, tally.pending, tally.damaged, tally.errors
    usage_only: dict[str, float] = {}
    files_usage_only = 0
    root_cost_files = 0
    child_costs: list[dict[str, Any]] = []
    # Each root transcript is read twice (facts, then events) rather than kept in memory: they can be large.
    facts = {path: claude_facts(path) for path in roots}
    continues, origin = chains(facts)
    root_costs: dict[Path, dict[str, Any]] = {}
    all_files = [*roots, *subagent_list]
    for path in all_files:
        is_subagent = path in subagent_files
        family = path.parent.parent.name if is_subagent else origin.get(path, path).stem
        file_cost: dict[str, Any] = {"cost_usd": 0.0, "models": {}}
        has_cost_state, file_usage = parse_claude_transcript(path, tally, file_cost, family)
        if has_cost_state:
            if is_subagent:
                child_costs.append({"file": str(path), **file_cost})
            else:
                root_cost_files += 1
                root_costs[path] = file_cost
        else:
            files_usage_only += 1
            for key, value in file_usage.items():
                usage_only[key] = usage_only.get(key, 0) + value

    tokens = _summarize_claude_tokens(len(all_files), root_costs, origin, facts, usage_only,
                                      files_usage_only, root_cost_files, child_costs, gaps)
    for cmd in pending.values():
        command_counts[cmd] += 1
    if pending:
        gaps.append(f"{len(pending)} Claude commands have no recorded result")
    if child_costs:
        gaps.append("Claude child cost states are listed separately; their overlap with root costs is unknown")
    gaps.extend(damaged)
    return {
        "raw_tool_calls": dict(raw_calls),
        "duplicate_tool_records": sum(raw_calls.values()) - sum(tool_calls.values()),
        "command_outcomes": {"success": sum(command_counts.values()) - len(pending) - sum(command_failures.values()),
                             "failure": sum(command_failures.values()), "unknown": 0, "pending": len(pending)},
        "sources": [{"path": str(p), "id": p.stem, "parent": p.parent.parent.name if p in subagent_files else None,
                     **({} if p in subagent_files else
                        {"start": facts[p]["start"], "end": facts[p]["end"],
                         **({"continues": continues[p].stem} if p in continues else {})})}
                    for p in all_files],
        "swfactory_errors": {command: dict(codes) for command, codes in errors.items()} if roots else None,
        "swfactory_errors_ambiguous": ({command: dict(codes) for command, codes in tally.ambiguous.items()}
                                       if roots else None),
        "coverage": {"calls": {"raw": sum(raw_calls.values()), "unique": sum(tool_calls.values()),
                               "status": "partial" if damaged else "observed"},
                     "command_results": {"known": sum(command_counts.values()) - len(pending),
                                         "pending": len(pending), "total": sum(command_counts.values())},
                     "usage": {"root_cost_files": root_cost_files, "root_files": len(roots),
                               "usage_only_files": files_usage_only, "aggregation": "root_sessions_only"}},
        "sessions": len(roots),
        "tool_calls": dict(tool_calls),
        "repeated_failing_commands": repeated_failing(command_counts, command_failures),
        "tokens": tokens,
        "subagents": len(subagent_files),  # already parsed above; avoid re-reading each transcript
    }


def parse_claude_transcript(
    path: Path, tally: Tally, cost: dict[str, Any], family: str,
) -> tuple[bool, dict[str, float]]:
    """Parse one Claude Code transcript (a session or a subagent's). Returns whether a `cost-state`
    entry was found, and this file's own per-message usage (meaningful only when it wasn't — a file
    with a cost-state entry has its cost added to `cost` instead, never both, to avoid double-counting).
    Any unreadable or malformed line is skipped, never raised."""
    try:
        stream: Iterator[Any] | None = jsonl(path)
    except OSError:
        stream = None
    return _parse_claude_events(stream, path.name, tally, cost, family)


def _parse_claude_events(
    stream: Iterator[Any] | list[Any] | None, filename: str, tally: Tally, cost: dict[str, Any], family: str,
) -> tuple[bool, dict[str, float]]:
    damaged = tally.damaged
    if stream is None:
        damaged.append(f"cannot read Claude file {filename}")
        return False, {}
    last_cost_state: dict[str, Any] | None = None
    file_usage: dict[str, float] = {}
    for event in stream:
        if event is BAD:
            damaged.append(f"malformed line in Claude file {filename}")
            continue
        if not isinstance(event, dict):
            continue
        etype = event.get("type")
        if etype == "cost-state":
            last_cost_state = event  # each entry is a running total for the whole file, not a delta
        elif etype == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_use"
                                                 and not b.get("id") for b in content):
                damaged.append(f"Claude file {filename} has calls without ids; deduplication is partial")
            _accumulate_assistant(event, tally, file_usage, family)
        elif etype == "user":
            _accumulate_user_result(event, tally, family)
    if last_cost_state is not None:
        if (not base.is_number(last_cost_state.get("totalCostUSD"))
                or last_cost_state.get("hasUnknownModelCost")):
            damaged.append(f"Claude file {filename} has incomplete cost-state data")
            return False, file_usage
        _accumulate_cost_state(last_cost_state, cost)
        return True, {}
    return False, file_usage


def _accumulate_cost_state(event: dict[str, Any], cost: dict[str, Any]) -> None:
    total = event.get("totalCostUSD")
    if base.is_number(total):
        cost["cost_usd"] += total
    usage_by_model = event.get("modelUsage")
    if not isinstance(usage_by_model, dict):
        return
    for model, usage in usage_by_model.items():
        if not isinstance(usage, dict):
            continue
        entry = cost["models"].setdefault(model, {})
        for key in ("inputTokens", "outputTokens", "thinkingTokens", "cacheReadInputTokens",
                    "cacheCreationInputTokens", "costUSD"):
            value = usage.get(key)
            if base.is_number(value):
                entry[key] = entry.get(key, 0) + value


def _accumulate_assistant(event: dict[str, Any], tally: Tally, fallback: dict[str, float], family: str) -> None:
    message = event.get("message")
    if not isinstance(message, dict):
        return
    usage = message.get("usage")
    if isinstance(usage, dict):
        message_id = message.get("id") or event.get("uuid")
        usage_key = (family, str(message_id)) if message_id else None
        previous = tally.seen_usage.setdefault(usage_key, {}) if usage_key else {}
        claude_adapter.add_message_usage(usage, previous, fallback)
    content = message.get("content")
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        name = block.get("name") or "unknown"
        tally.raw_calls[name] += 1
        tool_id, block_input = block.get("id"), block.get("input")
        if tool_id:
            tool_key = (family, str(tool_id))
            if tool_key in tally.seen_tools:
                continue
            tally.seen_tools.add(tool_key)
        tally.tool_calls[name] += 1
        if name == "Bash" and tool_id and isinstance(block_input, dict) and block_input.get("command"):
            tally.pending[f"{family}:{tool_id}"] = redact_secrets(str(block_input["command"]))


def _accumulate_user_result(event: dict[str, Any], tally: Tally, family: str) -> None:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_result":
            continue
        tool_use_id = block.get("tool_use_id")
        if not isinstance(tool_use_id, str):
            continue
        command = tally.pending.pop(f"{family}:{tool_use_id}", None)
        if not command:
            continue
        tally.command_counts[command] += 1
        if block.get("is_error"):
            tally.command_failures[command] += 1
        text = block.get("content")
        if isinstance(text, list):
            text = " ".join(str(b.get("text", "")) for b in text if isinstance(b, dict))
        _note_errors(command, text, tally.errors, tally.ambiguous)


def _extract_claude_facts(events: Iterator[dict[str, Any]], root: Path | None = None) -> dict[str, Any]:
    start = end = prompt = None
    skills: list[str] = []
    files: set[str] = set()
    ids: list[str] = []
    for event in events:
        if isinstance(event.get("timestamp"), str):
            start, end = start or event["timestamp"], event["timestamp"]
        kind = event.get("type")
        if kind in ("user", "assistant") and len(ids) < LEADING_IDS and isinstance(event.get("uuid"), str):
            ids.append(event["uuid"])
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if kind == "user" and not event.get("isMeta"):
            text = content if isinstance(content, str) else " ".join(
                b["text"] for b in content or [] if isinstance(b, dict) and isinstance(b.get("text"), str))
            if text.strip():
                prompt = prompt or _prompt(text)
                skills += [name for name in SLASH_COMMAND.findall(text) if name not in skills]
        elif kind == "assistant" and isinstance(content, list):
            for block in content:
                args = block.get("input") if isinstance(block, dict) else None
                if not isinstance(args, dict):
                    continue
                if block.get("name") == "Skill" and isinstance(args.get("skill"), str):
                    skills += [args["skill"]] if args["skill"] not in skills else []
                elif root and block.get("name") in EDIT_TOOLS and (rel := _factory_file(args.get("file_path"), root)):
                    files.add(rel)
    return {"start": start, "end": end, "prompt": prompt, "skills": skills, "files": sorted(files), "ids": ids}


def claude_facts(path: Path, root: Path | None = None) -> dict[str, Any]:
    """What one Claude transcript says about itself: when it ran, its first prompt, the skills it
    used, the leading message ids (to tell a resumed session) and, given the checkout `root`, the
    Factory files it edited there."""
    return _extract_claude_facts(_events(path), root)


def _factory_file(value: Any, root: Path) -> str | None:
    """`value` as a path in `root` when it is one of the files the Factory installs or reads."""
    if not isinstance(value, str):
        return None
    path = Path(value)
    try:
        rel = (path.relative_to(root) if path.is_absolute() else path).as_posix()
    except ValueError:
        return None
    return rel if rel.startswith(FACTORY_PREFIXES) or rel in FACTORY_FILES else None


def chains(facts: dict[Path, dict[str, Any]]) -> tuple[dict[Path, Path], dict[Path, Path]]:
    """Sessions that start with the same messages are one conversation resumed: `continues` maps each
    to the one it continues, `origin` each to the first of its conversation."""
    groups: dict[tuple[str, ...], list[Path]] = {}
    for path, fact in facts.items():
        if fact["ids"]:
            groups.setdefault(tuple(fact["ids"]), []).append(path)
    continues: dict[Path, Path] = {}
    origin: dict[Path, Path] = {}
    for group in groups.values():
        group.sort(key=lambda p: (facts[p]["end"] or "", p.name))
        continues.update(zip(group[1:], group, strict=False))
        origin.update({p: group[0] for p in group})
    return continues, origin


def max_chain_costs(entries: dict[Path, float], origin: dict[Path, Path],
                     facts: dict[Path, dict[str, Any]], gaps: list[str]) -> set[Path]:
    """Keep the highest-cost file per conversation chain (tie-break: latest `end`)."""
    groups: dict[Path, list[Path]] = {}
    for path in entries:
        groups.setdefault(origin.get(path, path), []).append(path)
    winners: set[Path] = set()
    for group in groups.values():
        group.sort(key=lambda p: (facts[p]["end"] or "", p.name))
        best = max(group, key=lambda p: (entries[p], facts[p]["end"] or "", p.name))
        for path in group[group.index(best) + 1:]:
            if 0 < entries[path] < entries[best]:
                gaps.append(f"Claude continued session {path.stem} reported lower cost (${entries[path]:.2f}) "
                            f"than predecessor {best.stem} (${entries[best]:.2f}); keeping max")
        winners.add(best)
    return winners


def codex_facts(row: dict[str, Any], root: Path) -> dict[str, Any]:
    start, end, prompt = row.get("timestamp"), None, None
    skills: list[str] = []
    files: set[str] = set()
    for event in _events(row["path"], skip=1):
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        end = event.get("timestamp") or end
        if payload.get("type") == "user_message" and prompt is None and isinstance(payload.get("message"), str):
            prompt = _prompt(payload["message"])
        elif payload.get("type") in ("function_call", "custom_tool_call"):
            texts = [t for t in (payload.get("input"), payload.get("arguments")) if isinstance(t, str)]
            for text in texts:
                skills += [m for m in SKILL_FILE.findall(text) if m not in skills]
                files |= {rel for m in PATCH_FILE.findall(text) if (rel := _factory_file(m.strip(), root))}
    return {"start": start, "end": end, "prompt": prompt, "skills": skills, "files": sorted(files)}
