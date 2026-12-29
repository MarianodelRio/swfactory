"""`swfactory improve extract` / `swfactory improve audit`: deterministic evidence for improving
swfactory itself.

Read-only, no LLM calls. `extract` reads `.factory/state/` (reused via `TaskStore`, already
authoritative for attempts and reviews) and, for each task's workspace, the matching Claude Code /
Codex session files on disk (and the Antigravity transcripts its run records point to) — the same
matching primitives `activity.py` already uses (`activity.claude_project_dir`, `system.path_key`),
read at full depth instead of the live board's thin slice. `audit` extends `memory.py`'s pattern of
plain structural checks to swfactory's own shipped `templates/skills/*`.

Every field from an agent's session file is read defensively: a key that is missing or
differently shaped is a coverage gap, never assumed to be zero (Codex's schema drifts across
`codex-cli` versions; its reasoning content is usually encrypted).

Raises FactoryError with this code: window_invalid (EXIT_USAGE): `--since`/`--until` is neither a
date nor a commit of this repository.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib import resources
from itertools import islice
from pathlib import Path
from typing import Any

from swfactory.adapters import git, telemetry
from swfactory.adapters.agents import antigravity as antigravity_adapter
from swfactory.adapters.agents import claude as claude_adapter
from swfactory.adapters.agents import codex as codex_adapter
from swfactory.adapters.telemetry import BAD, jsonl
from swfactory.app import init_skills, task_context
from swfactory.core import clock, system
from swfactory.core.output import EXIT_USAGE, FactoryError, mask_secrets
from swfactory.store import config, runs
from swfactory.store.state import State, TaskStore

REPEATED_LIMIT = 20

SKILL_MD_MAX_LINES = 120
REFERENCES_MAX_LINES = 300
DUPLICATE_MIN_WORDS = 8
RULE_LINE = re.compile(r"\b(must|never|always|do not|don't)\b", re.IGNORECASE)
RULE_FILES = ("AGENTS.md", "docs/conventions.md")
RULE_MAX_CHARS = 200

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

EmptyEvidence: dict[str, Any] = {
    "sessions": 0, "tool_calls": {}, "repeated_failing_commands": [], "tokens": {}, "subagents": 0,
}


# --- extract --------------------------------------------------------------------------------------


def window(since: str | None, until: str | None, cwd: Path) -> tuple[datetime | None, datetime | None]:
    """`--since` / `--until` as moments: an ISO date or time, or a commit (its committer date). A date
    given as `--until` includes that whole day."""
    return (_moment(since, cwd, False) if since else None, _moment(until, cwd, True) if until else None)


def _moment(text: str, cwd: Path, end: bool) -> datetime:
    try:
        moment = datetime.fromisoformat(text)
        if end and len(text) == len("2026-01-01"):
            moment += timedelta(days=1)
    except ValueError:
        try:
            if text.startswith("-"):
                raise FactoryError("window_invalid", text, EXIT_USAGE)
            moment = datetime.fromisoformat(git.commit_date(text, cwd))
        except (FactoryError, ValueError) as error:
            raise FactoryError("window_invalid", f"{text!r} is neither a date nor a commit of this repository",
                               EXIT_USAGE) from error
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _when(value: Any) -> datetime | None:
    """A time as transcripts and state write it; None when missing or not a time."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _inside(moment: datetime | None, since: datetime | None, until: datetime | None) -> bool:
    return moment is not None and (since is None or moment >= since) and (until is None or moment < until)


def _seconds(start: Any, end: Any) -> int | None:
    first, last = _when(start), _when(end)
    return round((last - first).total_seconds()) if first and last else None


def _tasks_in_window(store: TaskStore, since: datetime, until: datetime | None) -> list[str]:
    """Tasks whose first event or first attempt falls in the window."""
    found = []
    for path in sorted(store.root.glob("*.json")):
        record = store.read_task(path.stem)
        if record is None:
            continue
        attempts = record.get("attempts") or []
        stamps = [attempts[0].get("started_at") if attempts else None]
        try:
            with (store.root / f"{path.stem}.events.jsonl").open(encoding="utf-8") as handle:
                stamps.append(json.loads(handle.readline()).get("at"))
        except (OSError, ValueError, AttributeError):
            pass
        first = min((m for m in map(_when, stamps) if m), default=None)
        if _inside(first, since, until):
            found.append(path.stem)
    return found


def _tasks_span(store: TaskStore, task_ids: list[str]) -> tuple[datetime | None, datetime | None]:
    """From the first to the last event of the tasks, as a window (its end is exclusive); (None, None)
    when they have no events."""
    stamps: list[datetime] = []
    for task_id in task_ids:
        try:
            lines = (store.root / f"{task_id}.events.jsonl").read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            continue
        for line in lines:
            try:
                moment = _when(json.loads(line).get("at"))
            except (ValueError, AttributeError):
                continue
            if moment:
                stamps.append(moment)
    return (min(stamps), max(stamps) + timedelta(seconds=1)) if stamps else (None, None)


def extract(task_ids: list[str], store: TaskStore, home: Path, since: datetime | None = None,
            until: datetime | None = None, main: Path | None = None, *, all_tasks: bool = False) -> dict[str, Any]:
    """One evidence record per task id, plus a coverage summary. A task id is never dropped, even
    with no resolvable state or session. With `since`, also the tasks that started in the window and
    a `repo` block with the sessions of the main checkout `main` in it. Without `since`, that block
    covers the span of the requested tasks' events."""
    index = codex_adapter.index(home)
    folders = claude_adapter.roots(home)
    if all_tasks:
        task_ids = sorted(p.stem for p in store.root.glob("CHG-*.json") if "task" in (store.read_task(p.stem) or {}))
    elif since is not None:
        task_ids = list(dict.fromkeys([*task_ids, *_tasks_in_window(store, since, until)]))
    span = (since, until) if since is not None else _tasks_span(store, task_ids)
    task_runs = runs.by_subject(store.root)
    tasks = [_extract_one(task_id, store, home, index, folders, task_runs.get(("task", task_id), []))
             for task_id in task_ids]
    missing = [t["task"] for t in tasks if t["coverage"] == "missing"]
    summary = {"requested": len(task_ids), "resolvable": len(task_ids) - len(missing), "missing": missing}
    window_utc = {"since": since.astimezone(UTC).strftime(clock.STAMP) if since else None,
                  "until": until.astimezone(UTC).strftime(clock.STAMP) if until else None}
    result: dict[str, Any] = {"tasks": tasks, "coverage_summary": summary, "window": window_utc}
    if span[0] is not None and main is not None:
        result["repo"] = _repo_sessions(main, home, index, folders, span[0], span[1],
                                        [run for group in task_runs.values() for run in group])
    safe: dict[str, Any] = json.loads(mask_secrets(json.dumps(result)))
    return safe


def _extract_one(task_id: str, store: TaskStore, home: Path, index: list[dict[str, Any]], folders: list[Path],
                 task_runs: list[runs.Run]) -> dict[str, Any]:
    record = store.read_task(task_id)
    if record is None:
        return {"task": task_id, "coverage": "missing", "coverage_gaps": ["no task state recorded for this task"]}

    gaps: list[str] = []
    workspace = _workspace_path(record)
    if workspace is None:
        gaps.append("no workspace recorded for this task")
        claude: dict[str, Any] = dict(EmptyEvidence)
        codex: dict[str, Any] = dict(EmptyEvidence)
        antigravity: dict[str, Any] = dict(EmptyEvidence)
    else:
        registered = record.get("sessions", [])
        claude = _claude_evidence(home, workspace, gaps, registered, folders)
        selected = codex_adapter.select(index, workspace, registered, gaps)
        codex = telemetry.codex(selected, home, gaps)
        antigravity = _antigravity_evidence(task_runs, gaps)
        has_antigravity = (
            any(s.get("provider") == "antigravity" for s in registered)
            or any(a.get("agent") == "antigravity" or a.get("reviewer") == "antigravity"
                   for a in record.get("attempts") or [])
            or any(r.get("agent") == "antigravity" for r in record.get("review_runs") or [])
        )
        if has_antigravity and not any(r.get("provider") == "antigravity" for r in task_runs):
            gaps.append("this task used Antigravity but has no run record of it; its sessions are not included")
        if not (claude["sessions"] or claude["subagents"] or codex["sessions"] or antigravity["sessions"]):
            gaps.append("no resolvable Claude, Codex or Antigravity session for this task's workspace")
        for provider, data in (("claude", claude), ("codex", codex)):
            _label_sources(data.get("sources", []), provider, record, task_runs)
        registered_ids = {(s["provider"], s["id"]) for s in registered}
        inferred_roots = any((provider, source["id"]) not in registered_ids and not source.get("parent")
                             for provider, data in (("claude", claude), ("codex", codex))
                             for source in data.get("sources", []))
        if not registered or inferred_roots:
            gaps.append("session membership is inferred from workspace paths; external validation may be missing")

    lifecycle = _lifecycle(record, store)
    verifies = lifecycle.pop("verifies")
    if lifecycle["event_coverage"]["malformed_lines"]:
        gaps.append("task event history contains malformed lines; lifecycle counts are partial")
    if not lifecycle["event_coverage"]["available"]:
        gaps.append("task event history is unavailable; event-derived lifecycle counts are unknown")
    gaps = list(dict.fromkeys(gaps))
    if workspace is None or not (claude["sessions"] or claude["subagents"] or codex["sessions"]
                                 or antigravity["sessions"]):
        coverage = "missing"
    else:
        coverage = "partial" if gaps else "full"

    return {
        "task": task_id, "coverage": coverage, "coverage_gaps": gaps, "lifecycle": lifecycle,
        "session_membership": "registered_and_discovered" if record.get("sessions") else "inferred",
        "verifies": verifies,
        "swfactory_errors": claude.get("swfactory_errors"),
        "swfactory_errors_ambiguous": claude.get("swfactory_errors_ambiguous"),
        "evidence": {"claude": claude, "codex": codex, "antigravity": antigravity},
    }


def _workspace_path(record: State) -> Path | None:
    try:
        return task_context.workspace_path(record)
    except (KeyError, TypeError, IndexError):
        return None


def _lifecycle(record: State, store: TaskStore) -> dict[str, Any]:
    attempts = record.get("attempts") or []
    reviews = record.get("reviews") or []
    by_type: dict[str, dict[str, Any]] = {}
    for review in reviews:
        entry = by_type.setdefault(review.get("type", "unknown"), {"rounds": 0, "verdicts": []})
        entry["rounds"] += 1
        entry["verdicts"].append(review.get("verdict"))
    events: Counter[str] = Counter()
    verifies: list[dict[str, Any]] = []
    seen_runs: dict[Any, Any] = {}
    malformed = 0
    try:
        lines = (store.root / f"{record['task']}.events.jsonl").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        lines = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            malformed += 1
            continue
        if isinstance(event, dict) and isinstance(event.get("event"), str):
            events[event["event"]] += 1
            if event["event"] == "verify":
                verifies.append(_verify_entry(event, seen_runs))
    return {
        "unblocks": events["unblock"] if lines else None,
        "recovery_events": events["recover"] if lines else None,
        "event_coverage": {"available": bool(lines), "malformed_lines": malformed},
        "verifies": verifies if lines else None,
        "durations": {"attempts": [_seconds(a.get("started_at"), a.get("ended_at")) for a in attempts],
                      "review_runs": [_seconds(r.get("requested_at"), r.get("completed_at") or r.get("cancelled_at"))
                                      for r in record.get("review_runs") or []]},
        "review_requests": len(record.get("review_runs", [])),
        "review_results_recorded": len(reviews),
        "review_failures_applicable": sum(r.get("verdict") == "fail" and not r.get("historical") for r in reviews),
        "review_results_historical": sum(bool(r.get("historical")) for r in reviews),
        "review_period": record.get("review_period", 0),
        "review_diagnosis": record.get("review_diagnosis"),
        "review_history_scope": "recorded results only; unrecorded historical reviews are unknown",
        "state": record.get("state"), "blocked_reason": record.get("blocked_reason"),
        "attempts": len(attempts), "recoveries": max(0, len(attempts) - 1),
        "agents": [a.get("agent") for a in attempts],
        "models": [a.get("model") for a in attempts],
        "reviews": by_type,
        "review_rounds_total": len(reviews),
    }


def _verify_entry(event: dict[str, Any], seen: dict[Any, Any]) -> dict[str, Any]:
    """One `verify` event: when, on which commit, its result, the executions it ran and the ids of
    the results it carried over from an earlier verify (not repeated). Fields an older event lacks
    are None, not zero."""
    state: dict[str, Any] = event["state"] if isinstance(event.get("state"), dict) else {}
    checks: dict[str, Any] = state["checks"] if isinstance(state.get("checks"), dict) else {}
    carried = state.get("verification_runs")
    ran = []
    reused = []
    for run in carried if isinstance(carried, list) else []:
        if not isinstance(run, dict):
            continue
        mark = (run.get("commit"), run.get("evidence"), run.get("status"), run.get("seconds"))
        if seen.get(run.get("id")) == mark:
            reused.append(run.get("id"))
            continue
        seen[run.get("id")] = mark
        ran.append({"id": run.get("id"), "status": run.get("status"), "commit": run.get("commit"),
                    "seconds": run.get("seconds"), "exit_code": run.get("exit_code"),
                    "timed_out": run.get("timed_out")})
    return {"at": event.get("at"), "commit": checks.get("commit"), "status": checks.get("status"),
            "executions": ran, "reused": reused}


def _windows(record: State) -> list[tuple[str, datetime | None, datetime | None]]:
    """When the task's lead and its reviewers worked: each attempt and each review run."""
    attempts = [("lead", _when(a.get("started_at")), _when(a.get("ended_at"))) for a in record.get("attempts") or []]
    reviews = [("review", _when(r.get("requested_at")), _when(r.get("completed_at") or r.get("cancelled_at")))
               for r in record.get("review_runs") or []]
    return [*reviews, *attempts]  # a reviewer starts while the attempt is still open: reviews win


def _run_roles(task_runs: Sequence[runs.Run], provider: str) -> dict[str, str]:
    """The role of each session a run record of `provider` knows (`reviewer` is called `review`)."""
    return {sid: "review" if role == "reviewer" else role
            for r in task_runs
            if r.get("provider") == provider and (sid := r.get("session_id")) and (role := r.get("role"))}


def _label_sources(sources: list[dict[str, Any]], provider: str, record: State,
                   task_runs: Sequence[runs.Run] = ()) -> None:
    """Give each session a `role` and an `attribution`: `registered` (the task's `sessions` record), `run_record` (the
    run that launched it), `time_window` (it started during a review run or an attempt) or `unknown`.
    A subagent follows its parent."""
    registered = {s["id"]: s.get("role") for s in record.get("sessions") or [] if s.get("provider") == provider}
    launched = _run_roles(task_runs, provider)
    windows = _windows(record)
    by_id = {source["id"]: source for source in sources}
    for source in sources:
        known = registered.get(source["id"]) or registered.get(source["id"].removeprefix("agent-"))
        if known:
            source["role"], source["attribution"] = known, "registered"
        elif source["id"] in launched:
            source["role"], source["attribution"] = launched[source["id"]], "run_record"
        elif source.get("parent"):
            source["role"], source["attribution"] = "subagent", "unknown"  # Codex says `descendant`: not ours
        else:
            start = _when(source.get("start") or source.get("timestamp"))
            role = next((name for name, begin, end in windows
                         if start and begin and start >= begin and (end is None or start <= end)), None)
            source["role"], source["attribution"] = (role, "time_window") if role else ("unknown", "unknown")
    for source in sources:
        if source["role"] == "subagent" and source["attribution"] == "unknown":
            source["attribution"] = by_id.get(source.get("parent"), {}).get("attribution", "unknown")


def _repeated_failing(counts: Counter[str], failures: Counter[str]) -> list[dict[str, Any]]:
    keys = {c for c, n in counts.items() if n >= 2} | set(failures)
    triples = sorted(((c, counts.get(c, 0), failures.get(c, 0)) for c in keys), key=lambda t: (-t[2], -t[1]))
    return [{"command": c, "count": count, "failures": fails} for c, count, fails in triples[:REPEATED_LIMIT]]


# --- Antigravity sessions --------------------------------------------------------------------------


def _antigravity_transcript_path(run: runs.Run, gaps: list[str]) -> Path | None:
    if not isinstance(raw := run.get("transcript_path"), str) or not raw.strip():
        gaps.append(f"Antigravity run {run.get('id')} has no transcript recorded; its session is not included")
        return None
    return full if (full := Path(raw).with_name("transcript_full.jsonl")).is_file() else Path(raw)


def _parse_antigravity_run(run: runs.Run, path: Path, tally: _Tally, tokens: dict[str, float],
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
            calls.append(mask_secrets(line) if name == "run_command" and isinstance(line, str) else None)
    pending += unanswered()
    if path.name != "transcript_full.jsonl" and cut:
        gaps.append(f"no transcript_full.jsonl beside the transcript of run {run.get('id')}; "
                    "its tool arguments (commands) are cut")
    if not had_tokens:
        gaps.append(f"no token fields found in the Antigravity transcript of run {run.get('id')}")
    return {"start": start, "end": end, "subagents": subagents, "prompt": prompt, "pending": pending}


def _antigravity_evidence(task_runs: list[runs.Run], gaps: list[str]) -> dict[str, Any]:
    """The Antigravity sessions of a task, from the `transcript_path` of its run records."""
    chosen: dict[Path, runs.Run] = {}
    for run in task_runs:
        if run.get("provider") == "antigravity" and (path := _antigravity_transcript_path(run, gaps)):
            chosen.setdefault(path, run)
    tally = _Tally(damaged=gaps)
    tokens: dict[str, float] = {}
    models: Counter[str] = Counter()
    subagents = pending = 0
    sources: list[dict[str, Any]] = []
    for path, run in chosen.items():
        if parsed := _parse_antigravity_run(run, path, tally, tokens, models, gaps):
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
        "repeated_failing_commands": _repeated_failing(tally.command_counts, tally.command_failures),
        "tokens": {**tokens, "models": dict(models),
                   "scope": "summed over the model responses of the runs' transcripts"} if tokens else {},
        "subagents": subagents,  # `invoke_subagent` calls
    }


# --- Claude Code sessions --------------------------------------------------------------------------


@dataclass
class _Tally:
    """What the Claude transcripts of one report accumulate. A resumed session repeats what it continues,
    so `seen_tools`, `seen_usage` and `pending` can be shared between tallies; `damaged` collects gaps."""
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


def _claude_evidence(home: Path, workspace: Path, gaps: list[str],
                     registered: Sequence[Mapping[str, Any]], folders: list[Path]) -> dict[str, Any]:
    roots, subagent_files = claude_adapter.Claude().session_files(home, workspace, registered, gaps, folders=folders)

    tally = _Tally(damaged=[])
    tool_calls, command_counts, command_failures = tally.tool_calls, tally.command_counts, tally.command_failures
    raw_calls, pending, damaged, errors = tally.raw_calls, tally.pending, tally.damaged, tally.errors
    cost: dict[str, Any] = {"cost_usd": 0.0, "models": {}}
    usage_only: dict[str, float] = {}
    files_usage_only = 0
    root_cost_files = 0
    child_costs: list[dict[str, Any]] = []
    facts = {path: _claude_facts(path) for path in roots}
    continues, origin = _chains(facts)
    root_costs: dict[Path, dict[str, Any]] = {}
    for path in [*roots, *subagent_files]:
        family = path.parent.parent.name if path in subagent_files else origin.get(path, path).stem
        file_cost: dict[str, Any] = {"cost_usd": 0.0, "models": {}}
        has_cost_state, file_usage = _parse_claude_transcript(path, tally, file_cost, family)
        if has_cost_state:
            if path in subagent_files:
                child_costs.append({"file": str(path), **file_cost})
            else:
                root_cost_files += 1
                root_costs[path] = file_cost
        else:
            files_usage_only += 1
            for key, value in file_usage.items():
                usage_only[key] = usage_only.get(key, 0) + value

    winners = _max_chain_costs({p: c["cost_usd"] for p, c in root_costs.items()}, origin, facts, gaps)
    for path in winners:
        file_cost = root_costs[path]
        cost["cost_usd"] += file_cost["cost_usd"]
        for model, values in file_cost["models"].items():
            target = cost["models"].setdefault(model, {})
            for key, value in values.items():
                target[key] = target.get(key, 0) + value

    files_with_cost_state = len(roots) + len(subagent_files) - files_usage_only
    if (roots or subagent_files) and files_usage_only:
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
        tokens = {**cost, "files_with_cost_state": files_with_cost_state}
        if files_usage_only:
            tokens["files_usage_only"] = files_usage_only
            tokens["usage_only_tokens"] = usage_only
    else:
        tokens = {"estimated_from_usage": True, **usage_only}

    for cmd in pending.values():
        command_counts[cmd] += 1
    if pending:
        gaps.append(f"{len(pending)} Claude commands have no recorded result")
    if child_costs:
        gaps.append("Claude child cost states are listed separately; their overlap with root costs is unknown")
    gaps.extend(damaged)
    tokens["scope"] = "reported root-session totals; not a complete provider bill"
    if child_costs:
        tokens["subagent_cost_states"] = child_costs
    return {
        "raw_tool_calls": dict(raw_calls),
        "duplicate_tool_records": sum(raw_calls.values()) - sum(tool_calls.values()),
        "command_outcomes": {"success": sum(command_counts.values()) - len(pending) - sum(command_failures.values()),
                             "failure": sum(command_failures.values()), "unknown": 0, "pending": len(pending)},
        "sources": [{"path": str(p), "id": p.stem, "parent": p.parent.parent.name if p in subagent_files else None,
                     **({} if p in subagent_files else
                        {"start": facts[p]["start"], "end": facts[p]["end"],
                         **({"continues": continues[p].stem} if p in continues else {})})}
                    for p in [*roots, *subagent_files]],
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
        "repeated_failing_commands": _repeated_failing(command_counts, command_failures),
        "tokens": tokens,
        "subagents": len(subagent_files),  # already parsed above; avoid re-reading each transcript
    }


def _parse_claude_transcript(
    path: Path, tally: _Tally, cost: dict[str, Any], family: str,
) -> tuple[bool, dict[str, float]]:
    """Parse one Claude Code transcript (a session or a subagent's). Returns whether a `cost-state`
    entry was found, and this file's own per-message usage (meaningful only when it wasn't — a file
    with a cost-state entry has its cost added to `cost` instead, never both, to avoid double-counting).
    Any unreadable or malformed line is skipped, never raised."""
    damaged = tally.damaged
    last_cost_state: dict[str, Any] | None = None
    file_usage: dict[str, float] = {}
    try:
        stream = jsonl(path)
    except OSError:
        damaged.append(f"cannot read Claude file {path.name}")
        return False, {}
    for event in stream:
        if event is BAD:
            damaged.append(f"malformed line in Claude file {path.name}")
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
                damaged.append(f"Claude file {path.name} has calls without ids; deduplication is partial")
            _accumulate_assistant(event, tally, file_usage, family)
        elif etype == "user":
            _accumulate_user_result(event, tally, family)
    if last_cost_state is not None:
        if (type(last_cost_state.get("totalCostUSD")) not in (int, float)
                or last_cost_state.get("hasUnknownModelCost")):
            damaged.append(f"Claude file {path.name} has incomplete cost-state data")
            return False, file_usage
        _accumulate_cost_state(last_cost_state, cost)
        return True, {}
    return False, file_usage


def _accumulate_cost_state(event: dict[str, Any], cost: dict[str, Any]) -> None:
    total = event.get("totalCostUSD")
    if isinstance(total, int | float):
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
            if isinstance(value, int | float):
                entry[key] = entry.get(key, 0) + value


def _accumulate_assistant(event: dict[str, Any], tally: _Tally, fallback: dict[str, float], family: str) -> None:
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
            tally.pending[f"{family}:{tool_id}"] = mask_secrets(str(block_input["command"]))


def _accumulate_user_result(event: dict[str, Any], tally: _Tally, family: str) -> None:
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
    return " ".join(mask_secrets(text).split())[:PROMPT_CHARS]


def _events(path: Path, skip: int = 0) -> Iterator[dict[str, Any]]:
    """The JSON objects of a transcript, after its first `skip` lines; malformed lines and an unreadable
    file give nothing."""
    try:
        stream = jsonl(path)
    except OSError:
        return
    yield from (e for e in islice(stream, skip, None) if isinstance(e, dict))


def _claude_facts(path: Path, root: Path | None = None) -> dict[str, Any]:
    """What one Claude transcript says about itself: when it ran, its first prompt, the skills it
    used, the leading message ids (to tell a resumed session) and, given the checkout `root`, the
    Factory files it edited there."""
    start = end = prompt = None
    skills: list[str] = []
    files: set[str] = set()
    ids: list[str] = []
    for event in _events(path):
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


def _chains(facts: dict[Path, dict[str, Any]]) -> tuple[dict[Path, Path], dict[Path, Path]]:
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


def _codex_facts(row: dict[str, Any], root: Path) -> dict[str, Any]:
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


def _written_since(path: Path, since: datetime) -> bool:
    """Whether a transcript was written at or after `since`: an older one cannot hold a session that
    started in the window, so it is not read."""
    try:
        return path.stat().st_mtime >= since.timestamp()
    except OSError:
        return True  # reading it reports the problem


def _max_chain_costs(entries: dict[Path, float], origin: dict[Path, Path],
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


def _repo_sessions(main: Path, home: Path, index: list[dict[str, Any]], folders: list[Path],
                   since: datetime, until: datetime | None, all_runs: Sequence[runs.Run] = ()) -> dict[str, Any]:
    """The Claude, Codex and Antigravity sessions of the main checkout that started in the window."""
    gaps: list[str] = []
    deduped: dict[str, Path] = {}
    for p in (p for d in claude_adapter.project_dirs(folders, main) for p in d.glob("*.jsonl")
              if _written_since(p, since)):
        deduped.setdefault(system.resolved_key(p), p)
    found = sorted(deduped.values())
    facts = {path: _claude_facts(path, main) for path in found}
    continues, origin = _chains(facts)
    items: list[dict[str, Any]] = []
    claude_costs: dict[Path, float] = {}
    shared = _Tally(damaged=gaps)  # a resumed session repeats what it continues: its seen_* and pending carry over
    for path in sorted(facts, key=lambda p: (facts[p]["end"] or "", p.name)):  # a chain in order
        fact = facts[path]
        if not _inside(_when(fact["start"]), since, until):
            if not fact["start"]:
                gaps.append(f"Claude session {path.stem} has no timestamps; left out")
            continue
        tally = _Tally(gaps, seen_tools=shared.seen_tools, seen_usage=shared.seen_usage, pending=shared.pending)
        cost: dict[str, Any] = {"cost_usd": 0.0, "models": {}}
        has_cost, usage = _parse_claude_transcript(path, tally, cost, origin.get(path, path).stem)
        if has_cost:
            claude_costs[path] = cost["cost_usd"]
        items.append(_repo_item("claude", path.stem, fact, dict(tally.tool_calls), sum(tally.command_failures.values()),
                                cost["cost_usd"] if has_cost else None, None if has_cost else usage or None,
                                {c: dict(v) for c, v in tally.errors.items()},
                                continues[path].stem if path in continues else None))
    for row in index:
        if row["parent"] or not system.same_path(row["cwd"], main) or not _written_since(row["path"], since):
            continue
        fact = _codex_facts(row, main)
        if not _inside(_when(fact["start"]), since, until):
            continue
        data = telemetry.codex([row], home, gaps)
        items.append(_repo_item("codex", row["id"], fact, data["tool_calls"], data["command_outcomes"]["failure"],
                                None, data["tokens"] or None, None, None))
    seen_agy: set[str] = set()
    for run in all_runs:
        if (run.get("provider") != "antigravity" or run.get("subject", {}).get("kind") == "task"
                or not system.same_path(run.get("cwd"), main)):
            continue
        run_gaps: list[str] = []
        agy_path = _antigravity_transcript_path(run, run_gaps)
        if agy_path is not None and (key := system.resolved_key(agy_path)) in seen_agy:
            continue
        seen_agy.update([key] if agy_path is not None else [])
        tally = _Tally(damaged=run_gaps)
        run_tokens: dict[str, float] = {}
        parsed = _parse_antigravity_run(run, agy_path, tally, run_tokens, Counter(), run_gaps) if agy_path else None
        if _inside(_when((parsed["start"] if parsed else None) or run.get("created_at")), since, until):
            gaps.extend(run_gaps)
            if parsed:
                fact = {"start": parsed["start"] or run.get("created_at"), "end": parsed["end"],
                        "prompt": parsed["prompt"], "skills": [], "files": []}
                items.append(_repo_item("antigravity", str(run.get("session_id") or run.get("id")), fact,
                                        dict(tally.tool_calls), sum(tally.command_failures.values()), None,
                                        run_tokens or None, {c: dict(v) for c, v in tally.errors.items()}, None))
    items.sort(key=lambda item: item["start"] or "")
    costs = [claude_costs[p] for p in _max_chain_costs(claude_costs, origin, facts, gaps)]
    return {"path": str(main), "sessions": items, "cost_usd": sum(costs) if costs else None,
            "coverage_gaps": list(dict.fromkeys(gaps))}


def _repo_item(provider: str, session_id: str, fact: dict[str, Any], tools: dict[str, Any], failures: int,
               cost: float | None, tokens: dict[str, float] | None, errors: dict[str, Any] | None,
               continues: str | None) -> dict[str, Any]:
    return {"provider": provider, "id": session_id, "start": fact["start"], "end": fact["end"],
            "seconds": _seconds(fact["start"], fact["end"]), "first_prompt": fact["prompt"],
            "skills": fact["skills"], "factory_files_edited": fact["files"], "tool_calls": tools,
            "failures": failures, "cost_usd": cost, "tokens": tokens, "swfactory_errors": errors,
            **({"continues": continues} if continues else {})}


# --- audit ------------------------------------------------------------------------------------------


def audit(base: Any = None) -> dict[str, Any]:
    """Structural checks over swfactory's own shipped `templates/skills/*` (the same source
    `init_skills.py`'s `skill_files()` walks), extending `memory.py`'s plain, no-LLM pattern. `base`
    overrides the skills folder (for tests); the real command always reads the shipped package."""
    base = base if base is not None else resources.files("swfactory").joinpath("templates/skills")
    findings: list[dict[str, str]] = []
    seen_lines: dict[str, tuple[str, str]] = {}
    for skill in sorted(p.name for p in base.iterdir() if p.is_dir()):
        skill_dir = base.joinpath(skill)
        text = skill_dir.joinpath("SKILL.md").read_text(encoding="utf-8")
        lines = text.splitlines()
        if len(lines) > SKILL_MD_MAX_LINES:
            findings.append(_finding("skill_too_large", f"{skill}/SKILL.md",
                                     f"{len(lines)} lines (keep it within {SKILL_MD_MAX_LINES})"))
        description = _frontmatter_description(text)
        if description and "references/" in description:
            findings.append(_finding("unconditional_reference", f"{skill}/SKILL.md",
                                     "the frontmatter description names a references/ path, which loads for "
                                     "every skill-matching decision, not only when the skill actually runs"))
        findings += _check_duplicates(skill, "SKILL.md", lines, seen_lines)

        refs = skill_dir.joinpath("references")
        if refs.is_dir():
            for ref in sorted(p for p in refs.iterdir() if p.name.endswith(".md")):
                ref_lines = ref.read_text(encoding="utf-8").splitlines()
                rel = f"{skill}/references/{ref.name}"
                if len(ref_lines) > REFERENCES_MAX_LINES:
                    findings.append(_finding("skill_too_large", rel,
                                             f"{len(ref_lines)} lines (keep it within {REFERENCES_MAX_LINES})"))
                findings += _check_duplicates(skill, f"references/{ref.name}", ref_lines, seen_lines)
    return {"findings": findings}


def audit_installed(root: Path) -> dict[str, Any]:
    """The skills a repository has installed, not the shipped ones: the size and duplicate checks of
    `audit` per skills folder, which shipped files are `drifted` (mark older), `customized` (edited
    by hand), `missing`, the `unknown` factory skills the CLI no longer ships, and the `rules` (lines
    saying must/never/always/do not) of the installed skills, `AGENTS.md` and `docs/conventions.md`
    for a subagent to compare. Code finds the lines; it never judges contradictions."""
    bases = [base for base in init_skills.SKILL_BASES if (root / base).is_dir()]
    findings: list[dict[str, str]] = []
    for base in bases:
        folder = root / base
        if not any((d / "SKILL.md").is_file() for d in folder.iterdir() if d.is_dir()):
            continue
        for found in audit(_WithSkills(folder))["findings"]:
            findings.append({**found, "file": f"{base}/{found['file']}"})
    recorded = config.load_config(root / ".factory" / "config.toml").get("templates", {}) \
        if (root / ".factory").is_dir() else {}
    drifted, customized, missing = [], [], []
    for file in init_skills.skill_files_status(root, recorded):
        if file.missing:
            missing.append(file.path)
            continue
        if file.unreadable:
            continue
        if file.installed is None or file.installed < file.shipped:
            drifted.append(file.path)
        if file.customized:
            customized.append(file.path)
    shipped = {rel.split("/")[0] for rel in init_skills.skill_files()}
    unknown = sorted(f"{base}/{d.name}" for base in bases for d in (root / base).glob("factory-*")
                     if d.is_dir() and d.name not in shipped)
    return {"findings": findings,
            "installed": {"drifted": drifted, "customized": customized, "missing": missing, "unknown": unknown},
            "rules": _rules(root, bases)}


class _WithSkills:
    """The installed skills folder as `audit` reads a base: only folders that have a SKILL.md."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def iterdir(self) -> list[Path]:
        return [d for d in self.folder.iterdir() if (d / "SKILL.md").is_file()]

    def joinpath(self, name: str) -> Path:
        return self.folder / name


def _rules(root: Path, bases: list[str]) -> list[dict[str, Any]]:
    """Rule-like lines with file and line (masked, cut): a skill file identical to one already
    scanned in another skills folder is skipped."""
    files = [f"{base}/{p.relative_to(root / base).as_posix()}" for base in bases
             for p in sorted((root / base).rglob("*.md"))] + [f for f in RULE_FILES if (root / f).is_file()]
    seen: set[tuple[str, str]] = set()
    rules = []
    for rel in files:
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        key = (rel.partition("/")[2].partition("/")[2] if rel.startswith(init_skills.SKILL_BASES) else rel, text)
        if key in seen:
            continue
        seen.add(key)
        for number, line in enumerate(text.splitlines(), 1):
            if RULE_LINE.search(line):
                rules.append({"file": rel, "line": number, "text": mask_secrets(line.strip())[:RULE_MAX_CHARS]})
    return rules


def _frontmatter_description(text: str) -> str | None:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    if not match:
        return None
    for line in match.group(1).splitlines():
        if line.startswith("description:"):
            return line[len("description:"):].strip()
    return None


def _check_duplicates(
    skill: str, filename: str, lines: list[str], seen: dict[str, tuple[str, str]],
) -> list[dict[str, str]]:
    found = []
    for line in lines:
        normalized = re.sub(r"\s+", " ", line.strip().lower())
        if len(normalized.split()) < DUPLICATE_MIN_WORDS:
            continue
        previous = seen.get(normalized)
        if previous and previous[0] != skill:
            found.append(_finding("duplicated_instruction", f"{skill}/{filename}",
                                  f"shares a line with {previous[0]}/{previous[1]}: \"{normalized[:80]}\""))
        else:
            seen[normalized] = (skill, filename)
    return found


def _finding(check: str, path: str, detail: str) -> dict[str, str]:
    return {"check": check, "file": path, "detail": detail}
