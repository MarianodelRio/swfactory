"""Task catalog, design sync, task lookup and lead notes."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, cast

from swfactory.app.agents import replies
from swfactory.app.task_context import Context
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import design_model, task_states
from swfactory.domain.records import LeadTold
from swfactory.store import designs, runs
from swfactory.store.state import State, TaskStore, now


def _tell_reapproved_lead(task_id: str, record: State, store: TaskStore,
                          change_id: str | None, ctx: Context | None) -> str | None:
    change = change_id or task_id.rsplit(".", 1)[0]
    text = (f"The design of {change} was changed and approved again. "
            f"Read it again (swfactory design show {change}), then continue this task.")
    attempts = record.get("attempts") or []
    run_id = attempts[-1].get("run") if attempts else None
    try:
        if run_id and runs.liveness_of(store.root, str(run_id)) == "alive":
            receipt = replies.send(
                store.root,
                lambda: ctx or Context(store.root.parent.parent, store),
                str(run_id),
                text,
                "note",
                "swfactory",
            )
            store.update_task(task_id, lambda s: {**s, "lead_told": cast(LeadTold, {**receipt, "at": now()})},
                              "lead_told")
        else:
            note_ctx = ctx or Context(store.root.parent.parent, store)
            note(task_id, text, False, note_ctx)
    except (FactoryError, OSError):
        return f"lead_not_told: {task_id}"
    return None


def sync_with_design(task_ids: list[str], approved: bool, store: TaskStore,
                     change_id: str | None = None, ctx: Context | None = None,
                     digest: str | None = None) -> list[str]:
    """Keep the approved tasks of a change in step with its design: while the design does not match its
    approval, tasks in progress are blocked (`design_changed`); once it matches again (re-approval
    or a reverted edit), those tasks return to their previous state and their leads are told.
    A task whose lead asked for a change waits for another approved version: `digest` (the approved
    design) must differ from the one it asked to change. `done` tasks are not touched."""
    warnings: list[str] = []
    for task_id in task_ids:
        stored = store.read_task(task_id)
        if stored is None:
            continue
        if not approved and stored["state"] in task_states.BLOCKED_BY_DESIGN_CHANGE:
            block_fn = task_states.if_state(task_states.BLOCKED_BY_DESIGN_CHANGE, "block", task_states.DESIGN_CHANGED)
            store.update_task(task_id, block_fn, "design_changed")
        elif (approved and stored["state"] == "blocked"
              and stored.get("blocked_reason") in task_states.DESIGN_BLOCK_REASONS
              and not (stored.get("blocked_reason") == task_states.DESIGN_CHANGE_REQUESTED
                       and stored.get("redesign_from") == digest)):
            updated = store.update_task(task_id, task_states.if_state(("blocked",), "reapprove", None), "reapproved")
            if updated["state"] != "blocked":
                warning = _tell_reapproved_lead(task_id, updated, store, change_id, ctx)
                if warning:
                    warnings.append(warning)
    return warnings


_catalog_lock = threading.Lock()
_catalog_cache: dict[str, dict[str, tuple[tuple[Any, ...], bool, str | None, list[dict[str, Any]]]]] = {}


def catalog(ctx: Context, sync: bool = True, *, errors: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """Every task of every approved, not rejected change: id -> task definition plus `change`
    and whether the change's approval is still valid. Syncs each change with its design first,
    unless `sync` is False (read-only views)."""
    tasks: dict[str, dict[str, Any]] = {}
    dir_key = str(ctx.changes_dir)
    folders = designs.change_folders(ctx.changes_dir)
    with _catalog_lock:
        dir_cache = dict(_catalog_cache.get(dir_key, {}))
    present: set[str] = set()
    updates: dict[str, tuple[tuple[Any, ...], bool, str | None, list[dict[str, Any]]]] = {}
    for change_id, folder in folders:
        tasks_file = folder / "tasks.yaml"
        if not tasks_file.exists() or (folder / "rejection.json").exists():
            continue
        present.add(change_id)
        design_file = folder / "design.md"
        approval_file = folder / "approval.json"
        stamp = (system.file_stamp(design_file), system.file_stamp(tasks_file), system.file_stamp(approval_file))
        hit = dir_cache.get(change_id)
        if hit is not None and hit[0] == stamp:
            approved, digest, folder_tasks = hit[1], hit[2], hit[3]
            approval_present = stamp[2] is not None
        else:
            approval = designs.approval_of(folder)
            try:
                current = design_model.digest(designs.read_design(design_file))
            except FactoryError as exc:
                if errors is None:
                    raise
                errors.append(exc.message)
                continue
            approved = approval is not None and approval.get("design_digest") == current
            approval_present = approval is not None
            digest = approval.get("design_digest") if approval else None
            data = design_model.load_yaml(tasks_file.read_text(encoding="utf-8")) or {}
            folder_tasks = [
                {**task, "change": change_id, "approved": approved,
                 "design": f".factory/changes/{folder.name}/design.md",
                 "design_path": str(design_file)}
                for task in data.get("tasks", [])
            ]
            updates[change_id] = (stamp, approved, digest, folder_tasks)
        if sync and approval_present:
            sync_with_design([str(task["id"]) for task in folder_tasks], approved, ctx.store,
                             change_id=change_id, ctx=ctx, digest=digest)
        for task in folder_tasks:
            tasks[str(task["id"])] = dict(task)  # callers may change their copy, never the cache
    with _catalog_lock:
        cached = _catalog_cache.setdefault(dir_key, {})
        for cid, val in updates.items():
            cached[cid] = val
        for stale in [cid for cid in cached if cid not in present]:
            cached.pop(stale, None)
    return tasks


def find_task(task_id: str, ctx: Context) -> dict[str, Any]:
    all_tasks = catalog(ctx)
    if task_id not in all_tasks:
        raise FactoryError("task_not_found", f"no approved change has a task {task_id}", EXIT_PRECONDITION,
                           next="swfactory task list")
    return all_tasks[task_id]


def started_task(task_id: str, ctx: Context) -> tuple[dict[str, Any], State]:
    task = find_task(task_id, ctx)
    record = ctx.store.read_task(task_id)
    if record is None:
        raise FactoryError("task_not_started", f"{task_id} has not been claimed yet", EXIT_PRECONDITION,
                           next=f"swfactory task claim {task_id}")
    return task, record


def note(task_id: str, text: str, pause: bool, ctx: Context, *,
         guard: Callable[[State], None] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Leave a note (or a pause) for the lead agent; it reads it at its next checkpoint or before
    its first review."""
    started_task(task_id, ctx)

    def apply(state: State) -> State:
        if guard is not None:
            guard(state)
        state["notes"].append({"at": now(), "text": text, "pause": pause, "read": False})
        return state

    ctx.store.update_task(task_id, apply, "pause_note" if pause else "note")
    return {"task": task_id, "note": text, "pause": pause}, []
