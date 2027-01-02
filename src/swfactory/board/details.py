"""Design text, summary, and token counts for the board."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

from swfactory.app.agents import tokens
from swfactory.app.design import design
from swfactory.app.task_context import Context
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError, redact_secrets
from swfactory.domain import design_model, design_parse
from swfactory.store import designs
from swfactory.store.state import TaskStore

_design_lock = threading.Lock()
# folder path -> (design.md stamp, masked reader payload), like `board/changes.py`'s stamp cache.
_design_cache: dict[str, tuple[tuple[int, int] | None, dict[str, Any]]] = {}


def design_text(ctx: Context, change_id: str) -> dict[str, Any]:
    """A change's `design.md`, masked, for the page's design reader.

    Cached by `(folder, design.md stamp)` so opening the same design again does not re-read or
    re-parse it. A missing file is not cached."""
    change_id = design.full_id(change_id)
    folder = designs.change_folder(ctx.changes_dir, change_id) if design_model.CHANGE_ID.match(change_id) else None
    path = folder / "design.md" if folder else None
    if folder is None or path is None or not path.exists():
        raise FactoryError("change_not_found", f"{change_id} has no design yet", EXIT_PRECONDITION)
    stamp = system.file_stamp(path)
    key = str(folder)
    with _design_lock:
        hit = _design_cache.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
    meta = designs.read_change_meta(folder)
    text = meta.text or ""
    title = design_parse.TITLE.search(text)
    result = {"id": change_id, "title": redact_secrets(title.group(1).strip()) if title else change_id,
              "markdown": redact_secrets(text),
              "digest": meta.digest,  # what `approve` compares with
              "summary": design_summary(text)}
    with _design_lock:
        _design_cache[key] = (stamp, result)
    return result


def _line(value: Any, limit: int) -> str:
    plain = re.sub(r"[`*_]", "", " ".join(str(value).split()))
    return redact_secrets(plain if len(plain) <= limit else plain[:limit - 1].rstrip() + "…")


def design_summary(text: str) -> dict[str, Any] | None:
    """What a person reads first in a design, built from the design alone and without validating it: the
    first lines of its goal, its tasks as short lines and its acceptance criteria. A part that is missing or
    does not parse is left empty; None when nothing could be built. Masked."""
    text = design_model.normalize(text)
    body = design_model.prose(text, "Goal and scope")
    lines = [_line(line.strip().lstrip("-* ").strip(), 200) for line in body.splitlines() if line.strip()]
    goal = "\n".join(line for line in lines[:3] if line) or None
    found: list[dict[str, Any]] = []
    try:
        block = design_parse.task_block(text, [])
    except Exception:  # noqa: BLE001 - a design being written may have anything in its task block
        block = None
    for task in block or []:
        if not task.get("id"):
            continue
        brief = next((ln.strip() for ln in str(task.get("brief") or "").splitlines() if ln.strip()), "")
        needs = task.get("depends_on")
        review = task.get("review")
        found.append({"id": _line(task["id"], 40), "title": _line(task.get("title") or "", 120),
                      "brief": _line(brief, 200) or None,
                      "complexity": _line(task["complexity"], 20) if task.get("complexity") else None,
                      "review": None if review is None else bool(review),
                      "depends_on": [_line(d, 40) for d in needs] if isinstance(needs, list) else []})
    criteria = [{"id": m.group(1), "text": _line(m.group(2), 240)}
                for line in (design_model.section(text, "Acceptance criteria") or "").splitlines()
                if (m := design_parse.AC_LINE.match(line))]
    if not (goal or found or criteria):
        return None
    return {"goal": goal, "tasks": found, "criteria": criteria}


def task_tokens(state_dir: Path, task_id: str) -> dict[str, Any]:
    """What a task has cost in tokens, by role and kind, for `GET /api/tokens`."""
    task_id = task_id.strip()
    if not task_id:
        raise FactoryError("invalid_task_id", "'task' is required", EXIT_USAGE)
    if TaskStore(state_dir).read_task(task_id) is None:
        raise FactoryError("task_not_found", f"no task '{task_id}'", EXIT_PRECONDITION)
    return tokens.for_task(state_dir, task_id)
