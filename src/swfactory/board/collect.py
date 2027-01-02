"""Collect and assemble the `/api/board` snapshot payload."""

from __future__ import annotations

import functools
import re
import threading
import time
import zlib
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.adapters import git
from swfactory.app import activity, task_context
from swfactory.app import (
    why as app_why,
)
from swfactory.app.agents import limits
from swfactory.app.design import planning
from swfactory.app.improve import run as improve_run
from swfactory.app.init import trust
from swfactory.app.pilot import pilot as app_pilot
from swfactory.app.quick import records as quick_records
from swfactory.app.snapshot import RepoSnapshot, TaskExtras
from swfactory.app.task import approvals as task_approvals
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import evidence as task_evidence
from swfactory.app.task import status as task_status
from swfactory.app.task import views as task_views
from swfactory.app.task_context import Context
from swfactory.board import audit as board_audit
from swfactory.board import changes as board_changes
from swfactory.board import merges as board_merges
from swfactory.board import starts as board_starts
from swfactory.board import usage, watch
from swfactory.core import system
from swfactory.core.languages import say
from swfactory.core.output import FactoryError, capture_errors, redact_secrets
from swfactory.domain import card as domain_card
from swfactory.domain import pilot as domain_pilot
from swfactory.domain import task_states, verification
from swfactory.domain.records import PlanningDocument
from swfactory.domain.why import TaskFacts
from swfactory.store import config, locks, runs
from swfactory.store import pilot as store_pilot
from swfactory.store.state import State, empty_state, iso, now, prune_entered_at
from swfactory.store.state import parse as parse_stamp

QUICK_OPEN_DAYS = 7
ROW_SECONDS = 60.0  # the longest a task's row is reused while nothing it is made of changes
_INSTALLED_TTL = 60.0
_installed_lock = threading.Lock()
_installed_cache: tuple[float, tuple[str, ...]] | None = None


def _installed_providers() -> list[str]:
    """Installed agent providers, cached for `_INSTALLED_TTL` seconds to avoid `shutil.which` per poll."""
    global _installed_cache
    now_mono = time.monotonic()
    with _installed_lock:
        if _installed_cache is not None and now_mono - _installed_cache[0] < _INSTALLED_TTL:
            return list(_installed_cache[1])
    found = [a for a in config.AGENT_NAMES if trust.installed(a)] or list(config.AGENT_NAMES)
    with _installed_lock:
        _installed_cache = (now_mono, tuple(found))
    return found


def _age_offset(task_id: str, ttl: float) -> float:
    """A fixed head start in [0, ttl/2) for a task's cached entry, so entries computed together
    expire at different refreshes instead of all in one (an entry is never older than `ttl`)."""
    return (zlib.crc32(task_id.encode()) % 1000) / 1000 * ttl / 2


def _row_age_offset(task_id: str) -> float:
    """A fixed head start in [0, ROW_SECONDS/2) for a task's row, so rows that were computed together
    expire at different refreshes instead of all in one (a row is never older than ROW_SECONDS)."""
    return _age_offset(task_id, ROW_SECONDS)
SENSITIVE_SECONDS = 15.0  # how long uncommitted sensitive paths are reused when the git index is unchanged


def collect(ctx: Context, home: Path, *, fetch_usage: bool = True, orca_at: str | None = None,
            local_usage: dict[str, dict[str, Any]] | None = None,
            active_action: tuple[str, str] | None = None, fetch_remote: bool = True) -> dict[str, Any]:
    """The whole board as JSON. It never marks a task interrupted (`/factory-status` does that); the
    one state it applies is a usage limit an agent stopped at. The server records merges separately, and
    passes `fetch_remote=False` to show what its jobs last got from GitHub instead of asking, and
    `fetch_usage=False` to show the usage it already has instead of asking each provider's command."""
    with system.caching_process_starts():
        return _collect(ctx, home, fetch_usage=fetch_usage, orca_at=orca_at, local_usage=local_usage,
                        active_action=active_action, fetch_remote=fetch_remote)


def _collect(ctx: Context, home: Path, *, fetch_usage: bool, orca_at: str | None,
             local_usage: dict[str, dict[str, Any]] | None, active_action: tuple[str, str] | None,
             fetch_remote: bool) -> dict[str, Any]:
    cfg = ctx.config()
    base = ctx.base()
    plan_error: str | None = None
    try:
        plan = planning.read(ctx.store.root)
    except FactoryError as exc:  # the board still shows the tasks; the page shows the problem
        plan = {"schema_version": planning.SCHEMA_VERSION, "next_idea": 1, "ideas": [], "groups": {}, "todo": []}
        plan_error = exc.message
    todo = {t for t in plan.get("todo") or [] if isinstance(t, str)}
    accounts = ctx.accounts()
    orca_stamp = orca_at or now()
    if local_usage is None:  # each provider with its own local usage source, when Orca does not report it
        local_usage = {}
        for provider in (p for p in agent_providers.PROVIDERS if p.usage_source):
            found = accounts.get(provider.name) or {}
            if found.get("session") or found.get("weekly"):
                continue
            got = usage.fetch_provider_usage(provider, home, accounts) if fetch_usage else None
            if got is not None:
                local_usage[provider.name] = got
    transcripts = {p.name: p.session_roots(home, accounts) for p in agent_providers.PROVIDERS}
    design_errors: list[str] = []
    catalog = task_catalog.catalog(ctx, sync=False, errors=design_errors)
    run_index = runs.by_subject(ctx.store.root)
    stamps: dict[str, tuple[int, int] | None] = {}
    records: dict[str, State | None] = {}
    with capture_errors(functools.partial(board_audit.log_failure, ctx.store.root)):
        for task_id in catalog:  # the stamp first: a write meanwhile only recomputes the row next time
            stamps[task_id] = system.file_stamp(ctx.store.root / f"{task_id}.json")
            record = ctx.store.read_task(task_id)
            if record is not None and (record["state"] in task_states.WORKING or task_states.limited(record)):
                record = limits.refresh(task_id, ctx, home, run_index=run_index)
            records[task_id] = record
    done_ids = {tid for tid, rec in records.items() if rec is not None and rec["state"] == "done"}
    _prune(ctx, catalog, done_ids)
    if fetch_remote:
        watch.fetch_ci(ctx, records)
    with git.reading():
        return _collect_read(ctx, home, cfg, base, plan, plan_error, todo, accounts, orca_stamp,
                             local_usage, active_action, fetch_remote, transcripts, design_errors, catalog,
                             run_index, stamps, records)


def _collect_read(ctx: Context, home: Path, cfg: dict[str, Any], base: str | None,
                  plan: PlanningDocument, plan_error: str | None, todo: set[str], accounts: dict[str, Any],
                  orca_stamp: str, local_usage: dict[str, dict[str, Any]],
                  active_action: tuple[str, str] | None, fetch_remote: bool, transcripts: dict[str, list[Path]],
                  design_errors: list[str], catalog: dict[str, dict[str, Any]],
                  run_index: dict[tuple[str, str], list[runs.Run]],
                  stamps: dict[str, tuple[int, int] | None], records: dict[str, State | None]) -> dict[str, Any]:
    shared = (system.file_stamp(ctx.main_checkout / ".factory" / "config.toml"), base,
              git.ref_tips([f"refs/remotes/origin/{base}", f"refs/heads/{base}"], ctx.main_checkout)
              if base and any(records.values()) else "")
    heads = (git.worktree_heads(ctx.main_checkout)
             if any(r is not None and r["state"] in task_views.ACTIVE for r in records.values()) else {})
    pilot_state = store_pilot.read(ctx.store.root)
    mode = "autopilot" if domain_pilot.automatic(pilot_state) else "copilot"  # paused: nothing acts by itself
    now_at = now()
    repo = RepoSnapshot(cfg=cfg, catalog=catalog, records=records, run_index=run_index, planning_doc=plan,
                        verify_places=locks.verify_places(ctx.store.root),
                        landing=locks.landing_holder(ctx.store.root), accounts=accounts)
    rows: list[dict[str, Any]] = []
    task_extras: dict[str, TaskExtras] = {}
    for task in catalog.values():
        row, task_extras[task["id"]] = _task_row(ctx, home, repo, task, (stamps[task["id"]], *shared), heads,
                                                 transcripts, todo, pilot_state, fetch_remote)
        rows.append(row)
    _explain_rows(ctx, repo, rows, task_extras, mode, now_at)
    rows.sort(key=_order)
    changes = _changes(ctx, repo, rows, design_errors, mode, now_at)
    ideas = _ideas(ctx, repo, mode, now_at)
    usage_list = usage.usage_entries(accounts, local_usage, orca_stamp)
    return {
        "repo": ctx.main_checkout.name,
        "path": str(ctx.main_checkout),
        "base": ctx.base(),
        "generated_at": now(),
        "sources": {p.name: "ok" if p.has_sessions(home, accounts) else "unavailable"
                    for p in agent_providers.PROVIDERS},
        "usage": usage_list,
        "counts": {"planning": sum(1 for item in (*changes, *ideas) if item["card"]["notify"]),
                   "development": sum(1 for r in rows if r["card"]["notify"])},
        "ideas": ideas,
        "quick": _quick_items(ctx.store.root),
        "planning_error": "; ".join(dict.fromkeys(e for e in (plan_error, *design_errors) if e)) or None,
        "groups": sorted({c["group"] for c in changes if c["group"]}, key=lambda name: (name.casefold(), name)),
        "changes": changes,
        "rejected": [{"id": c["id"], "title": c["title"], "rejected_at": c["rejection"]["at"],
                      "reason": c["rejection"]["reason"], "path": c["path"]}
                     for c in sorted(changes, key=lambda c: str(c["rejection"]["at"] if c["rejection"] else ""),
                                     reverse=True) if c["phase"] == "rejected" and c["rejection"]],
        "tasks": [_shown(row) for row in rows],
        "approval_categories": [{"name": name, "description": category.get("description")}
                                for name, category in cfg["approvals"]["categories"].items()],
        "providers": {"installed": _installed_providers(),
                      "agent": cfg["agents"]["lead"] or None, "reviewer": cfg["agents"]["reviewer"] or None,
                      "machine": {"lead": pilot_state["lead"], "reviewer": pilot_state["reviewer"]}},
        "config": {"git": {"cleanup": bool(cfg["git"]["cleanup"])}},
        "analysis": improve_run.board_state(run_index),
        "pilot": app_pilot.board_payload(ctx, rows, usage_list, repo, active_action=active_action),
    }


def _task_row(ctx: Context, home: Path, repo: RepoSnapshot, task: dict[str, Any], stamps: tuple[Any, ...],
              heads: dict[Path, str], transcripts: dict[str, list[Path]], todo: set[str],
              pilot_state: dict[str, Any], fetch_remote: bool) -> tuple[dict[str, Any], TaskExtras]:
    """One task's row for the board, and what `why` is told of it."""
    cfg, run_index = repo.cfg, repo.run_index
    accounts = repo.accounts or {}
    record = repo.records[task["id"]]
    working = record is not None and record["state"] in task_states.WORKING
    active = record is not None and record["state"] in task_views.ACTIVE
    live = activity.liveness(record, ctx.store.root) if working and record else None
    missing = activity.workspace_missing(record) if active and record else False
    finished = record is not None and record["state"] == "to_merge"
    row = _row(task, record, live, missing, cfg, ctx, stamps, heads, run_index,
               catalog=repo.catalog, records=repo.records)
    row["ci"] = row["code_scanning"] = None
    if finished and record and fetch_remote:
        row["ci"] = watch.ci(ctx, task["id"], record)
        row["code_scanning"] = watch.code_scanning(ctx, task["id"], record)
    elif finished and record:
        row["ci"] = watch.cached(watch.ci_cache, ctx, task["id"], record)
        row["code_scanning"] = watch.cached(watch.scan_cache, ctx, task["id"], record)
    row["merge_wait"] = board_merges.merge_wait(ctx, task["id"], record)
    if place := repo.verify_places.get(task["id"]):  # set every time: it changes without the task changing
        row["verify_lock"] = place
    row["design_changed"] = active and not task["approved"]
    row["runs"] = (activity.runs(task["id"], record, home, ctx.store.root, roots=transcripts, index=run_index,
                                 scan_subagents=(record["state"] != "done"))
                   if record and record.get("workspace") else [])
    if ((row["review_status"] or {}).get("review") in ("running", "pending")
            and row["state"] in ("in_review", "to_merge")):
        activity.wait_for_review(row["runs"])  # a lead that waits in the background for its review
    row["todo"] = row["state"] in ("pending", "ready") and task["id"] in todo
    board_starts.mark_start(row, ctx.store.root)
    row["column"] = _column(row)
    row["can_resume"] = record is not None and limits.can_resume(record, accounts)
    row["can_relaunch"] = record is not None and limits.can_relaunch(record, accounts)
    row["can_cleanup"] = (record is not None and record["state"] == "done" and record.get("cleanup") != "done"
                          and bool(record.get("workspace")) and task_context.workspace_path(record).is_dir())
    row["can_continue"] = _can_continue(task, record, missing, run_index)
    row["sensitive"] = _sensitive(task["id"], record, cfg, ctx, stamps, heads) if active else []
    row["ci_fix"] = record.get("ci_fix") if record else None
    row["ci_fix_mode"] = cfg["git"]["ci_fix"]
    row["lead_run"] = (task_cards.last_attempt(record).get("run") or task_cards.last_attempt(record).get("terminal")
                       if record and record["state"] in task_views.ACTIVE else None)
    row["updated_at"] = iso(stamps[0][0] / 1e9) if record and stamps[0] else None
    row["merged_at"] = record.get("merged_at") if record else None
    row["merge_warnings"] = list((record.get("merge_warnings") if record else None) or [])
    row["merge_warnings_msg"] = [_merge_warning_msg(w) for w in row["merge_warnings"]]
    approvals = (record.get("category_approvals") if record else None) or []
    row["category_approvals"] = [{k: entry.get(k) for k in ("category", "approved_at", "note")}
                                 for entry in approvals]
    row["merge_requested"] = task["id"] in pilot_state.get("merge_requests", {})
    extras = TaskExtras(
        liveness=row["liveness"],
        broken=row["broken_link"],
        statuses=row["review_status"] or {},
        ci=row["ci"],
        scanning=row["code_scanning"],
        merge_wait_error=(row["merge_wait"] or {}).get("error"),
        merge_wait_checked_at=(row["merge_wait"] or {}).get("checked_at"),
        start_failed=row["start_failed"],
        starting_since=(row["starting"] or {}).get("since"),
        pilot_held=pilot_state.get("held") or {},
        sensitive=row["sensitive"],
        unpublished=row["unpublished"],
    )
    return row, extras


def _explain_rows(ctx: Context, repo: RepoSnapshot, rows: list[dict[str, Any]], task_extras: dict[str, TaskExtras],
                  mode: str, now_at: str) -> None:
    """Add each row's `why` and the card the page shows from it."""
    facts_cache: dict[str, TaskFacts] = {}
    for row in rows:
        tid = row["id"]
        row["why"] = app_why.explain_task(
            repo.catalog[tid], repo.records[tid], ctx,
            repo=repo, at=now_at, ask_ci=False, ask_base=False, facts_cache=facts_cache, task_extras=task_extras,
        )
        engine_fixes = row["ci_fix_mode"] != "off" and not row["ci_fix"]
        row["card"] = domain_card.card(
            row["why"], mode, "task", merge_requested=row["merge_requested"],
            engine_fixes_ci=engine_fixes,
            lead_fixes_ci=task_cards.lead_fixes_ci(tid, repo.records[tid], row["why"]["code"],
                                                   repo.run_index, engine_fixes))


def _changes(ctx: Context, repo: RepoSnapshot, rows: list[dict[str, Any]], design_errors: list[str], mode: str,
             now_at: str) -> list[dict[str, Any]]:
    """The changes of the Planning tab, each with who designs it and its `why` and card."""
    rows_by_change: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        rows_by_change.setdefault(str(row["change"]), []).append(row)
    plan = repo.planning_doc
    groups = {k: v for k, v in (plan.get("groups") or {}).items() if isinstance(v, str)}
    designers = plan.get("designers")
    designers = designers if isinstance(designers, dict) else {}
    changes = board_changes.changes(ctx, rows, groups, repo.cfg, designers, errors=design_errors)
    for change in changes:  # a change that came from an idea: who designs it, while in design
        found = designers.get(change["id"])
        if change["phase"] == "in_design" and isinstance(found, dict) and found.get("agent") in config.AGENT_NAMES:
            change["designer"] = found["agent"]
        agent = activity.designer(repo.run_index, found.get("idea") if isinstance(found, dict) else None, change["id"])
        change["agent"] = board_changes.shown_agent(agent)
        change["why"] = app_why.explain_change(
            change, rows_by_change.get(change["id"], ()), ctx, at=now_at, run_index=repo.run_index, planning_doc=plan
        )
        change["card"] = domain_card.card(change["why"], mode, "change")
    return changes


def _ideas(ctx: Context, repo: RepoSnapshot, mode: str, now_at: str) -> list[dict[str, Any]]:
    """The ideas of the Planning tab, each with who designs it and its `why` and card."""
    ideas = []
    for idea in repo.planning_doc.get("ideas") or []:
        if not isinstance(idea, dict):
            continue
        item = {**{k: idea.get(k) for k in ("id", "title", "text", "created_at", "state", "designing", "origin")},
                **board_changes.idea_agent(idea, repo.run_index)}
        item["why"] = app_why.explain_idea(item, ctx, at=now_at, run_index=repo.run_index)
        item["card"] = domain_card.card(item["why"], mode, "idea")
        ideas.append(item)
    return ideas


_rows: dict[tuple[str, str], tuple[tuple[Any, ...], float, dict[str, Any]]] = {}
_sensitive_cache: dict[tuple[str, str], tuple[tuple[Any, ...], tuple[str, ...], float, list[dict[str, Any]]]] = {}
UNREAD_ROW = {"review_runs", "memory_policy", "workspace", "reviews", "finding_status", "depends_on"}
UNREAD_RUN = {"started"}


_MERGE_WARNING_PATTERNS: tuple[tuple[re.Pattern[str], Any], ...] = (
    (re.compile(r"^the workspace of (\S+) was kept: (.+)$"),
     lambda m: say("The workspace of {task} was kept: {reason}", task=m.group(1), reason=m.group(2))),
    (re.compile(r"^the archive hook of (\S+) failed and was ignored: what it should have removed may be left behind \((.*)\)$"),  # noqa: E501
     lambda m: say("The archive hook of {task} failed and was ignored: what it should have removed may be left behind ({detail})", task=m.group(1), detail=m.group(2))),  # noqa: E501
    (re.compile(r"^the local branch (\S+) was kept: (.+)$"),
     lambda m: say("The local branch {branch} was kept: {reason}", branch=m.group(1), reason=m.group(2))),
    (re.compile(r"^the remote branch (\S+) was not deleted: (.+)$"),
     lambda m: say("The remote branch {branch} was not deleted: {reason}", branch=m.group(1), reason=m.group(2))),
)


def _merge_warning_msg(warning: str) -> dict[str, Any]:
    for pattern, builder in _MERGE_WARNING_PATTERNS:
        if match := pattern.match(warning):
            return dict(builder(match))
    return {"text": warning}


def _quick_items(state_dir: Path) -> list[dict[str, Any]]:
    """Open and published quick changes, plus the last 5 merged (newest first)."""
    try:
        entries = [e for e in reversed(quick_records.read(state_dir)["entries"]) if isinstance(e, dict)]
    except FactoryError as exc:
        board_audit.log_failure(state_dir, "quick_records.read", exc.message)
        return []
    recent = iso(time.time() - QUICK_OPEN_DAYS * 86400)  # an older open one was forgotten
    active = [e for e in entries if e.get("state") == "published"
              or (e.get("state") == "open" and str(e.get("started_at")) >= recent)]
    merged = [e for e in entries if e.get("state") == "merged"][:5]
    items: list[dict[str, Any]] = []
    for e in (*active, *merged):
        proof = e.get("proof")
        shown_proof = (
            {"before": proof.get("before"), "after": proof.get("after")}
            if isinstance(proof, dict) else None
        )
        items.append({
            "id": e.get("id"),
            "what": e.get("what"),
            "why": e.get("why"),
            "branch": e.get("branch"),
            "state": e.get("state"),
            "started_at": e.get("started_at"),
            "finished_at": e.get("finished_at"),
            "checks": e.get("checks"),
            "proof": shown_proof,
            "review": e.get("review"),
            "pull_request": e.get("pull_request"),
            "commit": e.get("commit"),
        })
    return items


def _shown(row: dict[str, Any]) -> dict[str, Any]:
    shown = {k: v for k, v in row.items() if k not in UNREAD_ROW}
    shown["runs"] = [{k: v for k, v in run.items() if k not in UNREAD_RUN} for run in row["runs"]]
    return shown


def _workspace_head(workspace: Path, heads: dict[Path, str] | None) -> str | None:
    if heads is not None:
        head = heads.get(workspace.resolve())
        if head is not None:
            return head
    return git.head(workspace)


def _row(task: dict[str, Any], record: State | None, live: str | None, missing: bool | None,
         cfg: dict[str, Any], ctx: Context, stamps: tuple[Any, ...],
         heads: dict[Path, str] | None = None,
         run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
         catalog: Mapping[str, Mapping[str, Any]] | None = None,
         records: Mapping[str, State | None] | None = None) -> dict[str, Any]:
    """`task_row` and `_details`, reused while the task's state, definition, design, config, base and
    (for an active task) workspace commit stay the same: the review gates cost several git calls.
    What Orca says and what depends on the clock is set every time."""
    merged = record is not None and record["state"] == "done"  # its reviews no longer matter: skip their git calls

    def compute() -> dict[str, Any]:
        row = task_status.task_row(task, record, live, missing, cfg, ctx, review_status=not merged,
                                   run_index=run_index, catalog=catalog, records=records)
        row.update(_details(task, record))
        row.update(board_changes.intro(task, ctx))
        return row

    design_stamp = system.file_stamp(ctx.main_checkout / task["design"])
    if record is None:
        dep_states = tuple(
            (dep, rec["state"] if (rec := (records or {}).get(dep)) is not None else None)
            for dep in task.get("depends_on") or ()
        )
        key: tuple[Any, ...] = ("none", *stamps, design_stamp, task, dep_states)
    else:
        workspace = task_context.workspace_path(record) if record.get("workspace") else None
        exists = workspace is not None and workspace.is_dir()
        active = record["state"] in task_views.ACTIVE
        head = _workspace_head(workspace, heads) if workspace and exists and active else None
        key = (*stamps, design_stamp, exists, head, task)
    cache_key = (str(ctx.store.root), task["id"])
    cached = _rows.get(cache_key)
    if cached is None or cached[0] != key or time.monotonic() - cached[1] >= ROW_SECONDS:
        row = compute()
        offset = _row_age_offset(task["id"]) if cached is None else 0.0
        _rows[cache_key] = (key, time.monotonic() - offset, row)
        return dict(row)
    if record is None:
        return dict(cached[2])
    attempt = task_cards.last_attempt(record)
    checkpoint = record.get("last_checkpoint")
    return {**cached[2], "liveness": live, "broken_link": missing,
            "minutes_since_checkpoint": task_views.minutes_since(
                (checkpoint.get("at") if checkpoint else None) or attempt.get("started_at"))}


def _index_path(cwd: Path) -> Path | None:
    """The git index file for `cwd` (checkout or worktree), without spawning git."""
    resolved = cwd.resolve()
    for folder in (resolved, *resolved.parents):
        dot_git = folder / ".git"
        if dot_git.is_dir():
            return dot_git / "index"
        if dot_git.is_file():
            try:
                text = dot_git.read_text(encoding="utf-8")
            except OSError:
                return None
            for line in text.splitlines():
                if line.startswith("gitdir:"):
                    target = line[len("gitdir:"):].strip()
                    if target:
                        return (folder / target) / "index"
            return None
    return None


def _sensitive(task_id: str, record: State | None, cfg: dict[str, Any], ctx: Context,
               stamps: tuple[Any, ...], heads: dict[Path, str] | None = None) -> list[dict[str, Any]]:
    """The sensitive categories an active task touches (see `task_approvals.sensitive_state`), reused while its
    record, config, base, workspace commit and git index stay the same (rechecked every `SENSITIVE_SECONDS`)."""
    if not (cfg["approvals"]["categories"] and record and record.get("workspace")):
        return []
    cwd = task_context.workspace_path(record)
    base = ctx.base()
    if not cwd.is_dir() or base is None:
        return []
    try:
        head = _workspace_head(cwd, heads)
        idx_path = _index_path(cwd)
        idx_stamp = system.file_stamp(idx_path) if idx_path is not None else None
        key = (*stamps, head, idx_stamp)
        cache_key = (str(ctx.store.root), task_id)
        cached = _sensitive_cache.get(cache_key)
        now_mono = time.monotonic()
        if cached is not None and cached[0] == key and now_mono - cached[2] < SENSITIVE_SECONDS:
            return cached[3]
        has_content = any(cat.get("content_patterns") for cat in cfg["approvals"]["categories"].values())
        pending = () if has_content else tuple(git.pending_paths(cwd))
        if not has_content and cached is not None and cached[0][:-1] == (*stamps, head) and cached[1] == pending:
            _sensitive_cache[cache_key] = (key, pending, now_mono, cached[3])
            return cached[3]
        found = task_approvals.sensitive_state(record, base, cwd, cfg)
    except FactoryError as exc:  # the board shows the task anyway
        board_audit.log_failure(ctx.store.root, "sensitive", exc.message, task=task_id)
        return []
    offset = _age_offset(task_id, SENSITIVE_SECONDS) if cached is None else 0.0
    _sensitive_cache[cache_key] = (key, pending, time.monotonic() - offset, found)
    return found


def _prune(ctx: Context, task_ids: Collection[str], done_ids: Iterable[str] = ()) -> None:
    """Forget tasks that left the catalog, and prune active/waiting caches of done tasks."""
    root = str(ctx.store.root)
    done = set(done_ids)
    for key in [k for k in _rows if k[0] == root and k[1] not in task_ids]:
        _rows.pop(key, None)
    for key in [k for k in _sensitive_cache if k[0] == root and (k[1] not in task_ids or k[1] in done)]:
        _sensitive_cache.pop(key, None)
    watch.prune(root, task_ids, done)
    board_merges.prune(root, task_ids, done)
    board_starts.prune(ctx.store.root, task_ids, done)
    prune_entered_at(ctx.store.root, task_ids, done)


def _number(task_id: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", task_id))


def _order(row: dict[str, Any]) -> tuple[Any, ...]:
    """Cards in each column: in Planning and To do what can start first (ready, then pending, by
    id); the most recent first everywhere else (merged most recently, for done)."""
    if row["column"] in ("planning", "todo"):
        return (row["column"], row["state"] != "ready", 0.0, _number(row["id"]))
    recent = (row.get("merged_at") if row["column"] == "done" else None) or row.get("updated_at")
    return (row["column"], False, -_epoch(recent), _number(row["id"]))


def _epoch(timestamp: str | None) -> float:
    """Seconds of an ISO timestamp; 0 (oldest) when there is none."""
    try:
        return parse_stamp(str(timestamp)).timestamp()
    except ValueError:
        return 0.0


def _column(row: dict[str, Any]) -> str:
    """Planning until the person sends a task to To do; then the state of its work. A blocked or
    interrupted task stays In progress (marked); a finished one waits In review to be merged."""
    state = row["state"]
    if row.get("starting"):  # Start was pressed: it is In progress at once, while its workspace is made
        return "in_progress"
    if state in ("pending", "ready"):
        return "todo" if row["todo"] else "planning"
    if state in ("in_progress", "blocked", "interrupted"):
        return "in_progress"
    if state in ("in_review", "to_merge"):
        return "in_review"
    return "done" if state == "done" else "planning"


def _details(task: dict[str, Any], record: State | None) -> dict[str, Any]:
    rec = record if record is not None else empty_state(task["id"])
    stored = rec.get("acceptance") or {}
    attempt = task_cards.last_attempt(rec)
    checks = rec.get("checks")
    return {
        "criteria": [{"id": ac, "how": verification.describe(how),
                      "status": entry.get("status", "pending") if (entry := stored.get(ac)) else "pending",
                      "evidence": entry.get("evidence") if entry else None}
                     for ac, how in task["acceptance"].items()],
        "checks": checks.get("status") if checks else None,
        "checks_quick_ci": task_evidence.deferred_quick_passed(rec),
        "checks_failed": [str(run.get("id")).removeprefix("check:").removeprefix("ac:").removeprefix("verification:")
                          for run in rec.get("verification_runs") or []
                          if run.get("status") in ("failed", "not_run")],
        "review_details": [{"type": r["type"], "round": r["round"], "verdict": r["verdict"],
                            "reviewer": r.get("reviewer"), "commit": r["commit"][:8], "at": r.get("at"),
                            "findings": [{"severity": f.get("severity"), "file": f.get("file"),
                                          "problem": redact_secrets(str(f.get("problem", "")))}
                                         for f in r.get("findings", [])]}
                           for r in rec.get("reviews", [])],
        "required_reviews": ["review"] if task.get("review") else [],
        "complexity": task.get("complexity"),
        "model": attempt.get("model"),
        "reviewer_model": attempt.get("reviewer_model"),
        "attempts": len(rec.get("attempts") or []),
        "started_at": attempt.get("started_at"),
        "blocked_suggestion": rec.get("blocked_suggestion"),
        "blocked_detail": redact_secrets(str(rec["blocked_detail"])) if rec.get("blocked_detail") else None,
    }


def _can_continue(task: dict[str, Any], record: State | None, missing: bool,
                  run_index: dict[tuple[str, str], list[runs.Run]]) -> bool:
    """Whether `task resume` can continue this task's lead session right now, from the runs already read."""
    if record is None or not task["approved"] or missing or not record.get("workspace"):
        return False
    if record["state"] not in ("interrupted", *task_states.WORKING):
        return False
    lead_id = task_cards.last_attempt(record).get("run")
    if not lead_id:
        return False
    lead = next((r for r in run_index.get(("task", task["id"]), []) if r["id"] == lead_id), None)
    if lead is None or not lead.get("session_id"):
        return False
    live = runs.liveness(lead)
    return live == "finished" if record["state"] in task_states.WORKING else live != "alive"
