"""The person's local planning data for the board's Planning tab: loose ideas, change groups and
the to-do list of tasks to start. Kept in `<state_dir>/planning.json`, written only here.

Every write is atomic (temp file + replace), happens under an exclusive lock with the whole
read-modify-write inside it, and goes through `mask_secrets`. Unknown keys are kept on rewrite.

Raises FactoryError with these codes:
- planning_corrupted (EXIT_ERROR): `planning.json` is unreadable or not a JSON object.
- usage_error (EXIT_USAGE): an idea or group name that is empty or too long.
- idea_not_found (EXIT_PRECONDITION): no idea has that id.
- idea_designing (EXIT_PRECONDITION): the idea already has a design conversation.
- change_not_found (EXIT_PRECONDITION): no change folder has that id.
- task_not_found / task_not_approved / task_started (EXIT_PRECONDITION): a task that cannot be
  put on the to-do list.
- agent_missing / effort_needs_model (EXIT_USAGE) and the `orca_*` codes: from the agent launch.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from swfactory import design, orca, system, tasks
from swfactory.output import EXIT_ERROR, EXIT_PRECONDITION, EXIT_USAGE, FactoryError, mask_secrets
from swfactory.state import now

_T = TypeVar("_T")
SCHEMA_VERSION = 1
IDEA_MAX = 300
GROUP_MAX = 60


def _file(state_dir: Path) -> Path:
    return state_dir / "planning.json"


def _defaults() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "next_idea": 1, "ideas": [], "groups": {}, "todo": []}


def read(state_dir: Path) -> dict[str, Any]:
    """The whole planning document with defaults filled in; a missing file is an empty document."""
    path = _file(state_dir)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _defaults()
    except (OSError, ValueError) as exc:
        raise FactoryError("planning_corrupted", f"{path} is unreadable: {exc}", EXIT_ERROR) from exc
    if not isinstance(loaded, dict):
        raise FactoryError("planning_corrupted", f"{path} is not a JSON object", EXIT_ERROR)
    data = {**_defaults(), **loaded}
    shapes: dict[str, type] = {"ideas": list, "groups": dict, "todo": list, "next_idea": int}
    for key, kind in shapes.items():
        if not isinstance(data[key], kind):
            raise FactoryError("planning_corrupted", f"{path}: '{key}' has the wrong type", EXIT_ERROR)
    return data


def _write(state_dir: Path, data: dict[str, Any]) -> None:
    text = mask_secrets(json.dumps(data, indent=2, ensure_ascii=False)) + "\n"
    fd, name = tempfile.mkstemp(dir=state_dir, prefix=".", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        system.replace(tmp, _file(state_dir))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _update(state_dir: Path, change: Callable[[dict[str, Any]], _T]) -> _T:
    """Read, apply `change` and write back, all under the planning lock. If `change` raises,
    nothing is written."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with system.exclusive_lock(state_dir / ".planning.mutex"):
        data = read(state_dir)
        result = change(data)
        _write(state_dir, data)
        return result


def _find(data: dict[str, Any], idea_id: str) -> dict[str, Any]:
    wanted = "I-" + idea_id.strip().upper().removeprefix("I-")
    for idea in data["ideas"]:
        if idea.get("id") == wanted:
            found: dict[str, Any] = idea
            return found
    raise FactoryError("idea_not_found", f"there is no idea {wanted}", EXIT_PRECONDITION)


def add_idea(state_dir: Path, text: str) -> tuple[dict[str, Any], list[str]]:
    """Save a loose idea: whitespace and newlines collapse to single spaces, 1-300 characters."""
    clean = re.sub(r"\s+", " ", text).strip()
    if not clean or len(clean) > IDEA_MAX:
        raise FactoryError("usage_error", f"an idea needs 1-{IDEA_MAX} characters (got {len(clean)})", EXIT_USAGE)

    def change(data: dict[str, Any]) -> dict[str, Any]:
        idea = {"id": f"I-{data['next_idea']}", "text": clean, "created_at": now(), "state": "open",
                "designing": None}
        data["next_idea"] += 1
        data["ideas"].append(idea)
        return idea

    return _update(state_dir, change), []


def drop_idea(state_dir: Path, idea_id: str) -> tuple[dict[str, Any], list[str]]:
    """Remove an idea (`3`, `i-3` or `I-3`)."""

    def change(data: dict[str, Any]) -> dict[str, Any]:
        idea = _find(data, idea_id)
        data["ideas"].remove(idea)
        return {"dropped": idea["id"]}

    return _update(state_dir, change), []


def design_idea(
    idea_id: str, agent: str | None, model: str | None, effort: str | None, ctx: tasks.Context
) -> tuple[dict[str, Any], list[str]]:
    """Start `/factory-design <idea>` with an agent in the main checkout's Orca workspace. The agent,
    model and effort are chosen like a lead launch does. On an Orca error the idea stays open."""

    def start(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        idea = _find(data, idea_id)
        if idea["state"] != "open":
            raise FactoryError("idea_designing", f"{idea['id']} already has a design conversation",
                               EXIT_PRECONDITION)
        chosen, warnings = tasks.launch_choices(agent, None, model, effort, ctx)
        lead = chosen["agent"]
        assert lead is not None  # launch_choices refuses a missing lead
        orca.check(tasks.min_version(ctx))
        launched = orca.launch_agent_in(f"path:{ctx.main_checkout}", lead, design_brief(idea),
                                        chosen["model"], chosen["effort"])
        idea["state"] = "designing"
        idea["designing"] = {"agent": lead, "model": chosen["model"], "terminal": launched["terminal"],
                             "started_at": now()}
        shown = {"idea": idea, "agent": lead, "model": chosen["model"], "terminal": launched["terminal"],
                 "message": "design started; continue the conversation in its Orca terminal"}
        return shown, warnings

    # The launch happens inside the lock so two designs of one idea never both start.
    return _update(ctx.store.root, start)


def design_brief(idea: dict[str, Any]) -> str:
    """The prompt that starts designing an idea; `/factory-design` reserves the change with
    `--idea <id>`, which retires the idea (see `retire_idea`)."""
    return f"/factory-design {idea['text']} (board idea {idea['id']}: reserve the change with --idea {idea['id']})"


def retire_idea(state_dir: Path, idea_id: str, change_id: str) -> list[str]:
    """The idea became a change: take it off the ideas and remember who designs the change. Never
    fails the reservation that calls it: a problem is a warning."""

    def apply(data: dict[str, Any]) -> dict[str, Any] | None:
        idea = _find(data, idea_id)
        data["ideas"].remove(idea)
        designers = data.get("designers")
        designers = designers if isinstance(designers, dict) else {}
        designers[change_id] = {**(idea.get("designing") or {}), "idea": idea["id"], "text": idea["text"]}
        data["designers"] = designers
        return None

    try:
        _update(state_dir, apply)
    except FactoryError as exc:
        return [f"the board idea was not retired: {exc.message}"]
    return []


def _group_name(name: str | None) -> str | None:
    clean = (name or "").strip()
    if not clean:
        return None
    if "\n" in clean or "\r" in clean or len(clean) > GROUP_MAX:
        raise FactoryError("usage_error", f"a group name is one line of 1-{GROUP_MAX} characters", EXIT_USAGE)
    return clean


def set_group(change_id: str, name: str | None, ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Name the group a change belongs to on the board; no name clears it."""
    change = design.full_id(change_id)
    if not design.CHANGE_ID.match(change) or design.change_folder(ctx.changes_dir, change) is None:
        raise FactoryError("change_not_found", f"there is no change {change_id}", EXIT_PRECONDITION)
    group = _group_name(name)

    def apply(data: dict[str, Any]) -> None:
        if group is None:
            data["groups"].pop(change, None)
        else:
            data["groups"][change] = group

    _update(ctx.store.root, apply)
    return {"change": change, "group": group}, []


def set_todo(task_id: str, remove: bool, ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Add a task to the to-do list (approved and not started) or take it off."""
    task_id = design.full_id(task_id)
    if not remove:
        task = tasks.catalog(ctx, sync=False).get(task_id)
        if task is None:
            raise FactoryError("task_not_found", f"no approved change has a task {task_id}", EXIT_PRECONDITION)
        if not task["approved"]:
            raise FactoryError("task_not_approved", f"the approval of {task['change']} is not valid",
                               EXIT_PRECONDITION)
        record = ctx.store.read_task(task_id)
        if record is not None:
            raise FactoryError("task_started", f"{task_id} is already {record['state']}", EXIT_PRECONDITION)

    def apply(data: dict[str, Any]) -> bool:
        if remove:
            if task_id not in data["todo"]:
                return False
            data["todo"].remove(task_id)
        elif task_id not in data["todo"]:
            data["todo"].append(task_id)
        return True

    changed = _update(ctx.store.root, apply)
    warnings = [f"{task_id} was not on the to-do list"] if remove and not changed else []
    return {"task": task_id, "todo": not remove}, warnings


def todo_ids(state_dir: Path) -> list[str]:
    """The task ids on the to-do list, in order."""
    return [str(t) for t in read(state_dir)["todo"]]


def prune_todo(state_dir: Path, keep: Callable[[str], bool]) -> None:
    """Drop the to-do ids for which `keep` is False (e.g. tasks that have since been started)."""
    if not _file(state_dir).exists():
        return

    def apply(data: dict[str, Any]) -> None:
        data["todo"] = [t for t in data["todo"] if keep(str(t))]

    _update(state_dir, apply)
