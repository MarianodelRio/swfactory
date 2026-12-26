"""Change and idea view models for the board Planning tab."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.app import activity, design, task_status
from swfactory.app.task_context import Context
from swfactory.board import attention
from swfactory.core.output import FactoryError, mask_secrets
from swfactory.domain import design_model
from swfactory.store import runs

SUMMARY_CHARS = 280
TITLE_CHARS = 120


def intro(task: dict[str, Any], ctx: Context) -> dict[str, Any]:
    """How the task panel opens: the task's brief, or the change's goal when it has none, and what it
    touches (its `scope`)."""
    text: str | None = str(task["brief"]).strip() if task.get("brief") else None
    source = "brief" if text else None
    if not text:
        path = ctx.main_checkout / task["design"]
        text = _summary(design_model.normalize(path.read_text(encoding="utf-8"))) if path.is_file() else None
        source = "goal" if text else None
    return {"intro": mask_secrets(text) if text else None, "intro_source": source,
            "scope": [mask_secrets(str(g)) for g in task.get("scope") or []],
            "needs": [str(d) for d in task.get("depends_on") or []]}


def changes(ctx: Context, rows: list[dict[str, Any]], groups: dict[str, str],
             cfg: dict[str, Any], designers: dict[str, Any]) -> list[dict[str, Any]]:
    """Every change as a feature: its phase, group, a summary of its goal and its tasks (those of
    a design not approved yet are only proposed)."""
    awaiting = set(task_status.awaiting_approval(ctx))
    approved = {change_id: design_model.approved_task_ids(folder)
                for change_id, folder in design_model.change_folders(ctx.changes_dir)}
    found = []
    for change_id, folder in design_model.change_folders(ctx.changes_dir):
        path = folder / "design.md"
        text = design_model.normalize(path.read_text(encoding="utf-8")) if path.exists() else None
        own = [r for r in rows if r["change"] == change_id]
        known = {r["id"] for r in own}
        title = design.TITLE.search(text) if text else None
        approval = design_model.approval_of(folder)
        criteria, proposed, problems = 0, [], 0
        if text is not None and change_id not in awaiting:  # approved: count its criteria, no validation
            criteria = sum(1 for line in (design_model.section(text, "Acceptance criteria") or "").splitlines()
                           if design.AC_LINE.match(line))
        elif text is not None:
            others = {task_id for other, ids in approved.items() if other != change_id for task_id in ids}
            try:
                parsed = design.parse_design(text, change_id, others, cfg["checks"])
                criteria = len(parsed["acceptance_criteria"])
                proposed = [{"id": str(t["id"]), "title": t.get("title"), "depends_on": t.get("depends_on", []),
                             "complexity": t.get("complexity")} for t in parsed["tasks"] if str(t["id"]) not in known]
            except FactoryError as exc:  # a design being written: show it, with how many problems remain
                problems = len(exc.details) or 1
        if (folder / "rejection.json").exists():
            phase = "rejected"
        elif text is None or (change_id in awaiting and problems):  # approving it would fail
            phase = "in_design"
        elif change_id in awaiting:
            phase = "awaiting_approval"
        elif own and all(r["state"] == "done" for r in own):
            phase = "done"
        elif any(r["state"] not in ("pending", "ready") for r in own):
            phase = "in_development"
        else:
            phase = "approved"
        critique = design.critique_status(change_id, ctx.store.root, text) if text and phase == "awaiting_approval" \
            else None
        found.append({"id": change_id,
                      "title": title.group(1).strip() if title else _idea_title(designers.get(change_id), folder.name),
                      "group": groups.get(change_id), "phase": phase,
                      "reapproval": phase == "awaiting_approval" and approval is not None,
                      "summary": _summary(text) if text else None, "criteria_count": criteria,
                      "problems_count": problems, "tasks": [r["id"] for r in own], "proposed": proposed,
                      "rejection": _rejection(folder) if phase == "rejected" else None,
                      "critique": critique,
                      "critique_warnings": design.critique_warnings(change_id, critique) if critique else [],
                      "path": f".factory/changes/{folder.name}/design.md"})
    return found


def _rejection(folder: Path) -> dict[str, Any]:
    """When, how and why a change was rejected, masked, for the page's Rejected section."""
    try:
        data = json.loads((folder / "rejection.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    data = data if isinstance(data, dict) else {}
    return {"at": data.get("rejected_at"), "method": data.get("method"),
            "reason": mask_secrets(str(data.get("reason") or ""))}


def _idea_title(designer: Any, folder_name: str) -> str:
    """The title of a change whose design has none yet: the title or text of the idea it came from,
    else its folder's."""
    title = designer.get("title") if isinstance(designer, dict) else None
    text = designer.get("text") if isinstance(designer, dict) else None
    chosen = title if isinstance(title, str) and title.strip() else text
    line = " ".join(chosen.split()) if isinstance(chosen, str) else ""
    if not line:
        return _folder_title(folder_name)
    return mask_secrets(line if len(line) <= TITLE_CHARS else line[:TITLE_CHARS - 1].rstrip() + "…")


def _folder_title(name: str) -> str:
    """`CHG-15-email-reminder` -> `Email reminder`: the title of a change whose design is not written yet."""
    match = design_model.CHANGE_FOLDER.match(name)
    slug = match.group(3) if match else None
    return slug.replace("-", " ").capitalize() if slug else name


def _summary(text: str) -> str | None:
    """The first paragraph of the design's goal, as plain text."""
    body = design_model.section(text, "Goal and scope") or design_model.section(text, "Context") or ""
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    for paragraph in re.split(r"\n\s*\n", body):
        plain = " ".join(line.strip().lstrip("-* ").strip() for line in paragraph.splitlines() if line.strip())
        plain = re.sub(r"[`*_]", "", plain).strip()
        if plain:
            return mask_secrets(plain if len(plain) <= SUMMARY_CHARS else plain[:SUMMARY_CHARS - 1].rstrip() + "…")
    return None


def idea_agent(idea: Mapping[str, Any], run_index: dict[tuple[str, str], list[runs.Run]]) -> dict[str, Any]:
    """The agent designing an idea: its state (`agent`) and what it needs from the person (`attention`).
    A designer that ended is not shown as running: its `agent.active` is false."""
    agent = activity.designer(run_index, idea.get("id")) if idea.get("state") == "designing" else None
    return {"agent": shown_agent(agent),
            "attention": attention.designer_asks(agent) or attention.designer_stopped(agent)}


def shown_agent(agent: dict[str, Any] | None) -> dict[str, Any] | None:
    keys = ("run", "role", "provider", "state", "status", "detail", "active", "last_activity", "can_reply", "event_at")
    return {k: agent[k] for k in keys} if agent else None
