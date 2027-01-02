"""`swfactory improve extract` / `swfactory improve audit`: deterministic evidence for improving
swfactory itself.

Read-only, no LLM calls. `extract` reads `.factory/state/` (reused via `TaskStore`, already
authoritative for attempts and reviews) and, for each task's workspace, the matching Claude Code /
Codex session files on disk (and the Antigravity transcripts and Grok session folders its run records
point to) — the same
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
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

from swfactory.adapters import git, telemetry
from swfactory.adapters.agents import claude as claude_adapter
from swfactory.adapters.agents import codex as codex_adapter
from swfactory.adapters.agents import sessions
from swfactory.app import task_context
from swfactory.app.init import skills as init_skills
from swfactory.core import clock, system
from swfactory.core.output import EXIT_USAGE, FactoryError, redact_secrets
from swfactory.store import config, runs
from swfactory.store.state import State, TaskStore

SKILL_MD_MAX_LINES = 120
REFERENCES_MAX_LINES = 300
DUPLICATE_MIN_WORDS = 8
RULE_LINE = re.compile(r"\b(must|never|always|do not|don't)\b", re.IGNORECASE)
RULE_FILES = ("AGENTS.md", "docs/conventions.md")
RULE_MAX_CHARS = 200


def empty_evidence() -> dict[str, Any]:
    """A fresh evidence of no sessions: each provider gets its own, nothing shared."""
    return {"sessions": 0, "tool_calls": {}, "repeated_failing_commands": [], "tokens": {}, "subagents": 0}


# Providers whose sessions are found from run records, not by scanning the workspace.
# (name, label, evidence, transcript path, parse)
_FROM_RUNS = (
    ("antigravity", "Antigravity", sessions.antigravity_evidence,
     sessions.antigravity_transcript_path, sessions.parse_antigravity_run),
    ("grok", "Grok", sessions.grok_evidence, sessions.grok_transcript_path, sessions.parse_grok_run),
)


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
    index = codex_adapter.build_index(home)
    folders = claude_adapter.session_roots(home)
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
    safe: dict[str, Any] = json.loads(redact_secrets(json.dumps(result)))
    return safe


def _extract_one(task_id: str, store: TaskStore, home: Path, index: list[dict[str, Any]], folders: list[Path],
                 task_runs: list[runs.Run]) -> dict[str, Any]:
    record = store.read_task(task_id)
    if record is None:
        return {"task": task_id, "coverage": "missing", "coverage_gaps": ["no task state recorded for this task"]}

    gaps: list[str] = []
    workspace = _workspace_path(record)
    from_runs = {name: empty_evidence() for name, *_rest in _FROM_RUNS}
    saw = False
    if workspace is None:
        gaps.append("no workspace recorded for this task")
        claude: dict[str, Any] = empty_evidence()
        codex: dict[str, Any] = empty_evidence()
    else:
        registered = record.get("sessions", [])
        claude = sessions.claude_evidence(home, workspace, gaps, registered, folders)
        selected = codex_adapter.select(index, workspace, registered, gaps)
        codex = telemetry.codex(selected, home, gaps)
        for name, label, evidence_fn, _path_fn, _parse_fn in _FROM_RUNS:
            from_runs[name] = evidence_fn(task_runs, gaps)
            if (_provider_used(record, name) and not any(r.get("provider") == name for r in task_runs)):
                gaps.append(f"this task used {label} but has no run record of it; its sessions are not included")
        saw = bool(claude["sessions"] or claude["subagents"] or codex["sessions"]
                   or any(data["sessions"] for data in from_runs.values()))
        if not saw:
            gaps.append("no resolvable Claude, Codex, Antigravity or Grok session for this task's workspace")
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
    if workspace is None or not saw:
        coverage = "missing"
    else:
        coverage = "partial" if gaps else "full"

    return {
        "task": task_id, "coverage": coverage, "coverage_gaps": gaps, "lifecycle": lifecycle,
        "session_membership": "registered_and_discovered" if record.get("sessions") else "inferred",
        "verifies": verifies,
        "swfactory_errors": claude.get("swfactory_errors"),
        "swfactory_errors_ambiguous": claude.get("swfactory_errors_ambiguous"),
        "evidence": {"claude": claude, "codex": codex, **from_runs},
    }


def _provider_used(record: State, name: str) -> bool:
    """Whether the task's sessions, attempts or review runs name `name` as their provider."""
    return (any(s.get("provider") == name for s in record.get("sessions") or [])
            or any(a.get("agent") == name or a.get("reviewer") == name for a in record.get("attempts") or [])
            or any(r.get("agent") == name for r in record.get("review_runs") or []))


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


def _written_since(path: Path, since: datetime) -> bool:
    """Whether a transcript was written at or after `since`: an older one cannot hold a session that
    started in the window, so it is not read."""
    try:
        return path.stat().st_mtime >= since.timestamp()
    except OSError:
        return True  # reading it reports the problem


def _repo_run_sessions(name: str, path_fn: Any, parse_fn: Any, all_runs: Sequence[runs.Run], main: Path,
                       since: datetime, until: datetime | None, gaps: list[str],
                       items: list[dict[str, Any]]) -> None:
    """Append one run-record provider's main-checkout sessions that started in the window."""
    seen: set[str] = set()
    for run in all_runs:
        if (run.get("provider") != name or run.get("subject", {}).get("kind") == "task"
                or not system.same_path(run.get("cwd"), main)):
            continue
        run_gaps: list[str] = []
        path = path_fn(run, run_gaps)
        if path is not None and (key := system.resolved_key(path)) in seen:
            continue
        if path is not None:
            seen.add(key)
        tally = sessions.Tally(damaged=run_gaps)
        run_tokens: dict[str, float] = {}
        parsed = parse_fn(run, path, tally, run_tokens, Counter(), run_gaps) if path else None
        if _inside(_when((parsed["start"] if parsed else None) or run.get("created_at")), since, until):
            gaps.extend(run_gaps)
            if parsed:
                fact = {"start": parsed["start"] or run.get("created_at"), "end": parsed["end"],
                        "prompt": parsed["prompt"], "skills": [], "files": []}
                items.append(_repo_item(name, str(run.get("session_id") or run.get("id")), fact,
                                        dict(tally.tool_calls), sum(tally.command_failures.values()), None,
                                        run_tokens or None, {c: dict(v) for c, v in tally.errors.items()}, None))


def _repo_sessions(main: Path, home: Path, index: list[dict[str, Any]], folders: list[Path],
                   since: datetime, until: datetime | None, all_runs: Sequence[runs.Run] = ()) -> dict[str, Any]:
    """The Claude, Codex, Antigravity and Grok sessions of the main checkout that started in the window."""
    gaps: list[str] = []
    deduped: dict[str, Path] = {}
    for p in (p for d in claude_adapter.project_dirs(folders, main) for p in d.glob("*.jsonl")
              if _written_since(p, since)):
        deduped.setdefault(system.resolved_key(p), p)
    found = sorted(deduped.values())
    facts = {path: sessions.claude_facts(path, main) for path in found}
    continues, origin = sessions.chains(facts)
    items: list[dict[str, Any]] = []
    claude_costs: dict[Path, float] = {}
    # A resumed session repeats what it continues: its seen_* and pending carry over.
    shared = sessions.Tally(damaged=gaps)
    for path in sorted(facts, key=lambda p: (facts[p]["end"] or "", p.name)):  # a chain in order
        fact = facts[path]
        if not _inside(_when(fact["start"]), since, until):
            if not fact["start"]:
                gaps.append(f"Claude session {path.stem} has no timestamps; left out")
            continue
        tally = sessions.Tally(gaps, seen_tools=shared.seen_tools, seen_usage=shared.seen_usage, pending=shared.pending)
        cost: dict[str, Any] = {"cost_usd": 0.0, "models": {}}
        has_cost, usage = sessions.parse_claude_transcript(path, tally, cost, origin.get(path, path).stem)
        if has_cost:
            claude_costs[path] = cost["cost_usd"]
        items.append(_repo_item("claude", path.stem, fact, dict(tally.tool_calls), sum(tally.command_failures.values()),
                                cost["cost_usd"] if has_cost else None, None if has_cost else usage or None,
                                {c: dict(v) for c, v in tally.errors.items()},
                                continues[path].stem if path in continues else None))
    for row in index:
        if row["parent"] or not system.same_path(row["cwd"], main) or not _written_since(row["path"], since):
            continue
        fact = sessions.codex_facts(row, main)
        if not _inside(_when(fact["start"]), since, until):
            continue
        data = telemetry.codex([row], home, gaps)
        items.append(_repo_item("codex", row["id"], fact, data["tool_calls"], data["command_outcomes"]["failure"],
                                None, data["tokens"] or None, None, None))
    for name, _label, _evidence_fn, path_fn, parse_fn in _FROM_RUNS:
        _repo_run_sessions(name, path_fn, parse_fn, all_runs, main, since, until, gaps, items)
    items.sort(key=lambda item: item["start"] or "")
    costs = [claude_costs[p] for p in sessions.max_chain_costs(claude_costs, origin, facts, gaps)]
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
                rules.append({"file": rel, "line": number, "text": redact_secrets(line.strip())[:RULE_MAX_CHARS]})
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


_EXTRACT_EVIDENCE = ("sessions", "subagents", "tool_calls", "repeated_failing_commands", "command_outcomes", "tokens")
_EXTRACT_TOKEN_DROP = ("models", "subagent_cost_states", "scope")
_EXTRACT_SOURCE = ("id", "role", "attribution", "continues", "start", "end")


def compact_extract(data: dict[str, Any]) -> dict[str, Any]:
    """`improve extract` for the skill's summary: per task its lifecycle, verifies, error codes and
    sessions with their roles; no file paths, raw counts or per-model cost states."""
    def provider(entry: dict[str, Any]) -> dict[str, Any]:
        kept = {key: entry[key] for key in _EXTRACT_EVIDENCE if key in entry}
        if isinstance(kept.get("tokens"), dict):
            kept["tokens"] = {k: v for k, v in kept["tokens"].items() if k not in _EXTRACT_TOKEN_DROP}
        return {**kept, "sources": [{k: s[k] for k in _EXTRACT_SOURCE if k in s} for s in entry.get("sources", [])]}

    tasks_out = [{**{k: v for k, v in task.items() if k != "evidence"},
                  **({"evidence": {name: provider(entry) for name, entry in task["evidence"].items()}}
                     if "evidence" in task else {})}
                 for task in data.get("tasks", [])]
    return {**data, "tasks": tasks_out} if "tasks" in data else data
