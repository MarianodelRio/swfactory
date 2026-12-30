"""Codex rollout adapter. Parse known envelopes; never execute transcript code."""

from __future__ import annotations

import json
import re
import shlex
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from itertools import islice
from pathlib import Path
from typing import Any, TypeGuard

from swfactory.core.output import redact_secrets

TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                "output_tokens", "reasoning_output_tokens", "total_tokens")
EXEC_NAMES = {"exec", "shell", "exec_command", "functions.exec", "functions.exec_command"}
REPEATED_LIMIT = 20
# One branch per quote, with disjoint alternatives inside: overlapping ones backtrack exponentially.
JS_COMMAND = re.compile(
    r"""tools\.exec_command\(\s*\{\s*cmd\s*:\s*(?:"(?P<dq>(?:[^"\\]|\\.)*)"|'(?P<sq>(?:[^'\\]|\\.)*)')(?=\s*[,}])""",
    re.DOTALL)
_EXIT_CODE_RE = re.compile(r"(?m)^(?:Process exited with code|Exit code:)\s*(-?\d+)\s*$")
_RUNNING_RE = re.compile(r"^(?:Script|Process) running\b")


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


def command(payload: dict[str, Any]) -> str | None:
    args = payload.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            pass
    if isinstance(args, dict):
        value = args.get("command", args.get("cmd"))
        if isinstance(value, str) and value:
            return redact_secrets(value)
        if isinstance(value, list) and value and all(isinstance(s, str) for s in value):
            return redact_secrets(shlex.join(value))
    for field in ("arguments", "input"):
        script = payload.get(field)
        if isinstance(script, str):
            matches = list(JS_COMMAND.finditer(script))
            if len(matches) == 1 and script.count("tools.exec_command(") == 1:
                quoted = matches[0]["dq"] if matches[0]["dq"] is not None else matches[0]["sq"]
                return redact_secrets(quoted.replace('\\"', '"').replace("\\'", "'"))
    return None


def outcome(value: Any) -> str:
    """Exit status from a result envelope, never from arbitrary command stdout."""
    if isinstance(value, str):
        try:
            return outcome(json.loads(value))
        except ValueError:
            # A native execution summary precedes Output. Do not search the output itself.
            header = value.split("Output:", 1)[0]
            match = _EXIT_CODE_RE.search(header)
            if match:
                return "success" if int(match[1]) == 0 else "failure"
            if _RUNNING_RE.match(header):
                return "pending"
            return "unknown"
    if isinstance(value, list):
        # Script runners place their summary first, followed by arbitrary printed output.
        # Only recognize a structured execution envelope in subsequent text blocks.
        parts = []
        for index, block in enumerate(value):
            if index and isinstance(block, dict) and block.get("type") in ("input_text", "text"):
                try:
                    data = json.loads(block.get("text", ""))
                except (ValueError, TypeError):
                    continue
                if (not isinstance(data, dict) or "exit_code" not in data
                        or not {"chunk_id", "wall_time_seconds", "session_id"}.intersection(data)):
                    continue
                parts.append(outcome(data))
            else:
                parts.append(outcome(block))
        known = [p for p in parts if p != "unknown"]
        return known[0] if len(known) == 1 else "unknown"
    if isinstance(value, dict):
        code = value.get("exit_code")
        if type(code) is int:
            return "success" if code == 0 else "failure"
        if value.get("session_id") is not None and code is None:
            return "pending"
        if value.get("type") in ("input_text", "text"):
            return outcome(value.get("text"))
        if "output" in value:
            return outcome(value["output"])
    return "unknown"


def _is_nonneg_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _is_own_usage_event(row: dict[str, Any], event: dict[str, Any]) -> bool:
    # Copied parent usage events precede the child's session creation.
    if not row["parent"]:
        return True
    row_ts, event_ts = row.get("timestamp"), event.get("timestamp")
    return bool(row_ts and event_ts and event_ts >= row_ts)


def _sqlite_usage(home: Path, ids: set[str]) -> dict[str, dict[str, float]]:
    path = home / ".codex/state_5.sqlite"
    if not path.is_file() or not ids:
        return {}
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            placeholders = ",".join("?" for _ in ids)
            rows = db.execute(f"SELECT id, tokens_used FROM threads WHERE id IN ({placeholders})", list(ids)).fetchall()
    except sqlite3.Error:
        return {}
    return {str(sid): {"total_tokens": float(value)} for sid, value in rows if _is_nonneg_number(value)}


def _parse_codex_rollouts(
    rows: list[dict[str, Any]], gaps: list[str],
) -> tuple[Counter[str], dict[tuple[str, str], dict[str, Any]], dict[tuple[str, str], set[str]],
           dict[str, dict[str, float]], int, int]:
    parents = {r["id"]: r["parent"] for r in rows}

    def root(sid: str) -> str:
        visited: set[str] = set()
        while parents.get(sid):
            if sid in visited:
                gaps.append("Codex session ancestry contains a cycle")
                break
            visited.add(sid)
            sid = parents[sid]
        return sid

    raw: Counter[str] = Counter()
    calls: dict[tuple[str, str], dict[str, Any]] = {}
    results: dict[tuple[str, str], set[str]] = {}
    usage: dict[str, dict[str, float]] = {}
    broken = 0
    missing_ids = 0
    for row in rows:
        family = root(row["id"])
        latest_usage: dict[str, float] = {}
        try:
            stream = jsonl(row["path"])
        except OSError:
            gaps.append(f"cannot read Codex session {row['id']}")
            continue
        for number, event in enumerate(islice(stream, 1, None), start=2):
            if event is BAD:
                broken += 1
                continue
            payload = event.get("payload") if isinstance(event, dict) else None
            if not isinstance(payload, dict):
                continue
            kind = payload.get("type") or event.get("type")
            call_id = payload.get("call_id") or payload.get("id")
            key = (family, str(call_id)) if call_id else (str(row["path"]), f"line-{number}")
            if kind in ("function_call", "custom_tool_call"):
                name = str(payload.get("name") or "unknown")
                raw[name] += 1
                if not call_id:
                    missing_ids += 1
                signature = json.dumps([name, payload.get("arguments"), payload.get("input")], sort_keys=True)
                if key in calls and calls[key]["signature"] != signature:
                    gaps.append(f"conflicting Codex call id {call_id}; kept separate")
                    key = (row["id"], str(call_id))
                calls.setdefault(key, {"name": name, "command": command(payload), "signature": signature,
                                       "session": row["id"]})
            elif kind in ("function_call_output", "custom_tool_call_output") and call_id:
                results.setdefault(key, set()).add(outcome(payload))
            elif kind == "token_count":
                info = payload.get("info")
                total = info.get("total_token_usage") if isinstance(info, dict) else None
                if isinstance(total, dict) and _is_own_usage_event(row, event):
                    latest_usage = {k: float(total[k]) for k in TOKEN_FIELDS if _is_nonneg_number(total.get(k))}
            elif (kind == "turn.completed" and isinstance(payload.get("usage"), dict)
                  and _is_own_usage_event(row, event)):
                # A per-turn usage event is additive; cumulative snapshots above replace it.
                for key_name in TOKEN_FIELDS:
                    value = payload["usage"].get(key_name)
                    if _is_nonneg_number(value):
                        latest_usage[key_name] = latest_usage.get(key_name, 0) + value
        if latest_usage:
            usage[row["id"]] = latest_usage
    return raw, calls, results, usage, broken, missing_ids


def _merge_session_usage(
    rows: list[dict[str, Any]], home: Path, usage: dict[str, dict[str, float]], gaps: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, float]]:
    sqlite_usage = _sqlite_usage(home, {r["id"] for r in rows})
    by_id = list({r["id"]: r for r in rows}.values())
    session_usage = []
    for row in by_id:
        sid = row["id"]
        totals = sqlite_usage.get(sid) or usage.get(sid)
        source = "sqlite" if sid in sqlite_usage else "rollout"
        session_usage.append({"session": sid, "source": source if totals else None,
                              "tokens": totals, "parent": row["parent"]})
        if not totals:
            gaps.append(f"no token fields found for Codex session {sid} (codex-cli schema drift?)")
    tokens: dict[str, float] = {}
    for item in session_usage:
        if not item["parent"]:
            for field, value in (item["tokens"] or {}).items():
                tokens[field] = tokens.get(field, 0) + value
    if any(item["parent"] and item["tokens"] for item in session_usage):
        gaps.append("Codex child usage is reported per session, excluded from aggregate tokens "
                    "to avoid inherited totals")
    return by_id, session_usage, tokens


def _summarize_outcomes(
    calls: dict[tuple[str, str], dict[str, Any]], results: dict[tuple[str, str], set[str]], gaps: list[str],
) -> tuple[Counter[str], Counter[str], Counter[str], list[dict[str, Any]]]:
    unique: Counter[str] = Counter()
    unsupported: Counter[str] = Counter()
    counts: Counter[str] = Counter()
    failures: Counter[str] = Counter()
    unknown: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    for key, call in calls.items():
        unique[call["name"]] += 1
        cmd = call["command"]
        if cmd is None:
            if call["name"] in EXEC_NAMES:
                unsupported[call["name"]] += 1
            continue
        counts[cmd] += 1
        observed = results.get(key, set()) - {"unknown"}
        final = observed & {"success", "failure"}
        if len(final) == 1:
            status = final.pop()
        elif len(final) > 1:
            status = "unknown"
        else:
            status = "pending" if "pending" in observed or key not in results else "unknown"
        outcomes[status] += 1
        if status == "failure":
            failures[cmd] += 1
        elif status in ("unknown", "pending"):
            unknown[cmd] += 1
    if unsupported:
        gaps.append(f"{sum(unsupported.values())} Codex execution calls have unsupported arguments; "
                    "see unsupported_calls")
    if outcomes["unknown"] or outcomes["pending"]:
        gaps.append(f"Codex command outcomes: {outcomes['unknown']} unknown, {outcomes['pending']} pending")
    repeated = []
    for cmd in sorted(counts, key=lambda c: (-failures[c], -counts[c], c)):
        if counts[cmd] >= 2 or failures[cmd] or unknown[cmd]:
            item = {"command": cmd, "count": counts[cmd], "failures": failures[cmd]}
            if unknown[cmd]:
                item["unknown"] = unknown[cmd]
            repeated.append(item)
    return unique, unsupported, outcomes, repeated[:REPEATED_LIMIT]


def codex(rows: list[dict[str, Any]], home: Path, gaps: list[str]) -> dict[str, Any]:
    raw, calls, results, usage, broken, missing_ids = _parse_codex_rollouts(rows, gaps)
    by_id, session_usage, tokens = _merge_session_usage(rows, home, usage, gaps)
    unique, unsupported, outcomes, repeated = _summarize_outcomes(calls, results, gaps)
    if broken or missing_ids:
        gaps.append(f"Codex evidence has {broken} malformed lines and {missing_ids} calls without ids")
    known = outcomes["success"] + outcomes["failure"]
    return {"sessions": len(by_id), "tool_calls": dict(unique),
            "raw_tool_calls": dict(raw), "duplicate_tool_records": sum(raw.values()) - sum(unique.values()),
            "unsupported_calls": dict(unsupported), "repeated_failing_commands": repeated,
            "command_outcomes": {s: outcomes[s] for s in ("success", "failure", "unknown", "pending")},
            "tokens": tokens, "usage_by_session": session_usage,
            "token_scope": "reported root-session totals; child totals listed separately; not billed cost",
            "subagents": sum(bool(r["parent"]) for r in by_id),
            "sources": [{**r, "path": str(r["path"])} for r in rows],
            "coverage": {"calls": {"status": "partial" if broken or missing_ids else "observed",
                                    "raw": sum(raw.values()), "unique": sum(unique.values())},
                         "command_results": {"known": known, "total": sum(outcomes.values()),
                                             "unknown": outcomes["unknown"], "pending": outcomes["pending"]},
                         "usage": {"known": sum(bool(s["tokens"]) for s in session_usage),
                                   "total": len(session_usage), "aggregation": "root_sessions_only"}}}
