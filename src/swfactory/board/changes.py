"""Change and idea view models for the board Planning tab."""

from __future__ import annotations

import copy
import re
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.app import activity
from swfactory.app.design import design
from swfactory.app.task_context import Context
from swfactory.core import system
from swfactory.core.output import FactoryError, redact_secrets
from swfactory.domain import design_model, design_parse
from swfactory.store import designs, runs

SUMMARY_CHARS = 280
TITLE_CHARS = 120
_changes_lock = threading.Lock()
_changes_cache: dict[str, dict[str, tuple[tuple[Any, ...], dict[str, Any]]]] = {}
_approved_cache: dict[str, dict[str, tuple[tuple[int, int] | None, list[str]]]] = {}
_draft_cache: dict[str, dict[str, tuple[tuple[int, int] | None, frozenset[str], Any,
                                       tuple[int, list[dict[str, Any]], int]]]] = {}


def intro(task: dict[str, Any], ctx: Context) -> dict[str, Any]:
    """How the task panel opens: the task's brief, or the change's goal when it has none, and what it
    touches (its `scope`)."""
    text: str | None = str(task["brief"]).strip() if task.get("brief") else None
    source = "brief" if text else None
    if not text:
        path = ctx.main_checkout / task["design"]
        text = _summary(design_model.normalize(designs.read_design(path))) if path.is_file() else None
        source = "goal" if text else None
    return {"intro": redact_secrets(text) if text else None, "intro_source": source,
            "scope": [redact_secrets(str(g)) for g in task.get("scope") or []],
            "needs": [str(d) for d in task.get("depends_on") or []]}


def _read_change_meta(folder: Path) -> dict[str, Any]:
    meta = designs.read_change_meta(folder)
    text = meta.text
    awaiting = text is not None and not meta.rejected and not meta.is_current
    title = design_parse.TITLE.search(text) if text else None
    criteria = 0
    if text is not None and not awaiting:
        criteria = sum(1 for line in (design_model.section(text, "Acceptance criteria") or "").splitlines()
                       if design_parse.AC_LINE.match(line))
    return {
        "text": text if awaiting else None,
        "digest": meta.digest,
        "title": redact_secrets(title.group(1).strip()) if title else None,
        "summary": _summary(text) if text else None,
        "approval": meta.approval,
        "has_design": text is not None,
        "rejected": meta.rejected,
        "current": meta.is_current,
        "awaiting": awaiting,
        "criteria": criteria,
        "rejection": _rejection(meta.rejection or {}) if meta.rejected else None,
    }


def changes(ctx: Context, rows: list[dict[str, Any]], groups: dict[str, str],
             cfg: dict[str, Any], designers: dict[str, Any],
             *, errors: list[str] | None = None) -> list[dict[str, Any]]:
    """Every change as a feature: its phase, group, a summary of its goal and its tasks (those of
    a design not approved yet are only proposed)."""
    rows_by_change: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        rows_by_change.setdefault(str(row["change"]), []).append(row)
    folders = designs.change_folders(ctx.changes_dir)
    dir_key = str(ctx.changes_dir)
    with _changes_lock:
        dir_cache = dict(_changes_cache.get(dir_key, {}))
        dir_approved = dict(_approved_cache.get(dir_key, {}))
        dir_draft = dict(_draft_cache.get(dir_key, {}))
    present: set[str] = set()
    updates: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}
    metas: list[tuple[str, Path, tuple[int, int] | None, dict[str, Any]]] = []
    any_awaiting = False
    for change_id, folder in folders:
        present.add(change_id)
        design_stamp = system.file_stamp(folder / "design.md")
        stamp = (design_stamp, system.file_stamp(folder / "approval.json"),
                 system.file_stamp(folder / "rejection.json"))
        hit = dir_cache.get(change_id)
        if hit is not None and hit[0] == stamp:
            meta = hit[1]
        else:
            try:
                meta = _read_change_meta(folder)
            except FactoryError as exc:
                if errors is None:
                    raise
                errors.append(redact_secrets(exc.message))
                continue
            updates[change_id] = (stamp, meta)
        if meta["awaiting"]:
            any_awaiting = True
        metas.append((change_id, folder, design_stamp, meta))

    approved: dict[str, list[str]] = {}
    approved_updates: dict[str, tuple[tuple[int, int] | None, list[str]]] = {}
    if any_awaiting:
        for cid, folder in folders:
            tasks_stamp = system.file_stamp(folder / "tasks.yaml")
            cached_ids = dir_approved.get(cid)
            if cached_ids is not None and cached_ids[0] == tasks_stamp:
                approved[cid] = cached_ids[1]
            else:
                ids = designs.approved_task_ids(folder)
                approved[cid] = ids
                approved_updates[cid] = (tasks_stamp, ids)

    draft_updates: dict[str, tuple[tuple[int, int] | None, frozenset[str], Any,
                                   tuple[int, list[dict[str, Any]], int]]] = {}
    awaiting_ids: set[str] = set()
    found = []
    checks = cfg["checks"]
    for change_id, folder, design_stamp, meta in metas:
        own = rows_by_change.get(change_id, [])
        known = {r["id"] for r in own}
        text = meta["text"]
        approval = meta["approval"]
        criteria, proposed, problems = meta["criteria"], [], 0
        if text is not None and meta["awaiting"]:
            awaiting_ids.add(change_id)
            others = frozenset(task_id for other, ids in approved.items() if other != change_id for task_id in ids)
            draft_hit = dir_draft.get(change_id)
            if (draft_hit is not None and draft_hit[0] == design_stamp and draft_hit[1] == others
                    and draft_hit[2] == checks):
                criteria, all_proposed, problems = draft_hit[3]
            else:
                parsed, problems = design_parse.draft(text, change_id, set(others), checks)
                all_proposed = []
                if parsed is not None:  # else a design being written: show it, with how many problems remain
                    criteria = len(parsed["acceptance_criteria"])
                    all_proposed = [{"id": str(t["id"]),
                                     "title": redact_secrets(str(t["title"])) if t.get("title") is not None else None,
                                     "depends_on": t.get("depends_on", []),
                                     "complexity": t.get("complexity")} for t in parsed["tasks"]]
                draft_updates[change_id] = (design_stamp, others, copy.deepcopy(checks),
                                            (criteria, all_proposed, problems))
            proposed = [p for p in all_proposed if p["id"] not in known]
        phase = design_model.change_phase(
            rejected=meta["rejected"], has_design=meta["has_design"], approved=meta["current"],
            problems=problems, task_states=[r["state"] for r in own])
        critique = design.critique_status(change_id, ctx.store.root, text) if text and phase == "awaiting_approval" \
            else None
        found.append({"id": change_id,
                      "title": meta["title"] or _idea_title(designers.get(change_id), folder.name),
                      "group": groups.get(change_id), "phase": phase,
                      "reapproval": phase == "awaiting_approval" and approval is not None,
                      "summary": meta["summary"], "digest": meta["digest"], "criteria_count": criteria,
                      "problems_count": problems, "tasks": [r["id"] for r in own], "proposed": proposed,
                      "rejection": meta["rejection"] if phase == "rejected" else None,
                      "critique": critique,
                      "critique_warnings": design.critique_warnings(change_id, critique) if critique else [],
                      "critique_warnings_msg": design.critique_warnings_say(change_id, critique) if critique else [],
                      "path": f".factory/changes/{folder.name}/design.md"})
    with _changes_lock:
        cached = _changes_cache.setdefault(dir_key, {})
        cached.update(updates)
        for stale in [cid for cid in cached if cid not in present]:
            cached.pop(stale, None)
        app_cached = _approved_cache.setdefault(dir_key, {})
        app_cached.update(approved_updates)
        for stale in [cid for cid in app_cached if cid not in present]:
            app_cached.pop(stale, None)
        draft_cached = _draft_cache.setdefault(dir_key, {})
        draft_cached.update(draft_updates)
        for stale in [cid for cid in draft_cached if cid not in present or cid not in awaiting_ids]:
            draft_cached.pop(stale, None)
    return found


def _rejection(data: dict[str, Any]) -> dict[str, Any]:
    """When, how and why a change was rejected, masked, for the page's Rejected section."""
    return {"at": data.get("rejected_at"), "method": data.get("method"),
            "reason": redact_secrets(str(data.get("reason") or ""))}


def _idea_title(designer: Any, folder_name: str) -> str:
    """The title of a change whose design has none yet: the title or text of the idea it came from,
    else its folder's."""
    title = designer.get("title") if isinstance(designer, dict) else None
    text = designer.get("text") if isinstance(designer, dict) else None
    chosen = title if isinstance(title, str) and title.strip() else text
    line = " ".join(chosen.split()) if isinstance(chosen, str) else ""
    if not line:
        return _folder_title(folder_name)
    return redact_secrets(line if len(line) <= TITLE_CHARS else line[:TITLE_CHARS - 1].rstrip() + "…")


def _folder_title(name: str) -> str:
    """`CHG-15-email-reminder` -> `Email reminder`: the title of a change whose design is not written yet."""
    match = design_model.CHANGE_FOLDER.match(name)
    slug = match.group(3) if match else None
    return slug.replace("-", " ").capitalize() if slug else name


def _summary(text: str) -> str | None:
    """The first paragraph of the design's goal, as plain text."""
    title = "Goal and scope" if design_model.section(text, "Goal and scope") else "Context"
    body = design_model.prose(text, title)
    for paragraph in re.split(r"\n\s*\n", body):
        plain = " ".join(line.strip().lstrip("-* ").strip() for line in paragraph.splitlines() if line.strip())
        plain = re.sub(r"[`*_]", "", plain).strip()
        if plain:
            return redact_secrets(plain if len(plain) <= SUMMARY_CHARS else plain[:SUMMARY_CHARS - 1].rstrip() + "…")
    return None


def idea_agent(idea: Mapping[str, Any], run_index: dict[tuple[str, str], list[runs.Run]]) -> dict[str, Any]:
    """The agent designing an idea and its state. A designer that ended is not shown as running: its
    `agent.active` is false."""
    agent = activity.designer(run_index, idea.get("id")) if idea.get("state") == "designing" else None
    return {"agent": shown_agent(agent)}


def shown_agent(agent: dict[str, Any] | None) -> dict[str, Any] | None:
    keys = ("run", "role", "provider", "state", "status", "detail", "active", "last_activity", "can_reply", "event_at",
            "subagent_running")
    return {k: agent[k] for k in keys} if agent else None
