"""Sensitive-category approvals for tasks (`[approvals.categories]`).

Raises FactoryError with these codes:
- category_unknown (EXIT_PRECONDITION): `task approve-category` names no category in `approvals.categories`.
- category_not_touched (EXIT_PRECONDITION): `task approve-category` for a category the task does not touch.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.app import task_context
from swfactory.app.review import status as review_status
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import views as task_views
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError
from swfactory.domain import sensitive, task_states
from swfactory.domain.records import CategoryApproval
from swfactory.store.state import State, iso, now

WAIT_APPROVAL_POLL = 1.0


def unapproved_categories(task_id: str, record: State, cwd: Path, base: str, cfg: dict[str, Any]) -> list[str]:
    """A `finish` problem for each sensitive category the branch touches without its approval, or
    with an approval that a later change to the files that trigger it made outdated."""
    problems = []
    for found in sensitive_state(record, base, cwd, cfg, worktree=False):
        if found["state"] == sensitive.APPROVED:
            continue
        name, files = found["category"], ", ".join(found["files"])
        if found["state"] == sensitive.OUTDATED:
            problems.append(f"the approval of the sensitive category '{name}' is outdated: "
                            f"{', '.join(found['changed'])} changed since commit {found['approval']['commit'][:7]}; "
                            f"the person approves again with swfactory task approve-category {task_id} {name} "
                            f"--note '<why>'")
            continue
        about = f" ({found['description']})" if found["description"] else ""
        problems.append(f"the change touches the sensitive category '{name}'{about} in {files}: the person approves "
                        f"it with swfactory task approve-category {task_id} {name} --note '<why>'")
    return problems


def _touching(files: list[str], base: str, cwd: Path, cfg: dict[str, Any],
              worktree: bool = False) -> dict[str, list[str]]:
    """The sensitive categories (`approvals.categories`) the branch touches, with the files that
    trigger each; with `worktree`, uncommitted changes count too."""
    return sensitive.touching(files, cfg["approvals"]["categories"],
                              lambda matched: git.changed_lines(base, matched, cwd, worktree))


def touched_categories(files: list[str], base: str, cwd: Path, cfg: dict[str, Any],
                       worktree: bool = False) -> list[str]:
    return list(_touching(files, base, cwd, cfg, worktree))


def sensitive_state(record: State | None, base: str, cwd: Path, cfg: dict[str, Any],
                    worktree: bool = True) -> list[dict[str, Any]]:
    """The sensitive categories the task touches, each with its files, `needed | approved | outdated`
    (an approval ends when one of the files that triggered it changes) and its approval."""
    categories = cfg["approvals"]["categories"]
    if not categories or not cwd.is_dir():
        return []
    files = git.changed_files(base, cwd)
    if worktree:
        files = sorted({*files, *(path for found in git.uncommitted(cwd) for path in found)})
    touched = _touching(files, base, cwd, cfg, worktree)
    if not touched:
        return []
    head = git.head(cwd) or "HEAD"
    approvals = record.get("category_approvals") if record else None
    entries: dict[str, CategoryApproval] = {e["category"]: e for e in approvals or []}
    shown = []
    for name, matched in touched.items():
        entry = entries.get(name)
        digest = sensitive.files_digest(git.blob_ids(head, matched, cwd))
        state = sensitive.status(entry, digest)
        changed: list[str] = []
        if state == sensitive.OUTDATED and entry:
            changed = _changed_since(entry, matched, head, cwd) or matched
        shown.append({
            "category": name, "description": categories[name].get("description"), "files": matched, "state": state,
            "approval": {"approved_at": entry.get("approved_at"), "note": entry.get("note"),
                         "commit": entry.get("commit"), "legacy": not entry.get("digest")} if entry else None,
            "changed": changed,
        })
    return shown


def _changed_since(entry: Mapping[str, Any], matched: list[str], head: str, cwd: Path) -> list[str]:
    paths = sorted({*matched, *(entry.get("files") or [])})
    try:
        then = git.blob_ids(entry["commit"], paths, cwd)
    except FactoryError:  # the approved commit is gone: nothing says which one changed
        return []
    now_ = git.blob_ids(head, paths, cwd)
    return [path for path in paths if then[path] != now_[path]]


def _sensitive_of(record: State | None, ctx: Context, worktree: bool = True) -> list[dict[str, Any]]:
    """`sensitive_state` of a task with a workspace; nothing without one or when the base is unknown."""
    cfg = task_context.task_config(ctx)
    if not (cfg["approvals"]["categories"] and record and record.get("workspace")):
        return []
    base = ctx.base()
    return sensitive_state(record, base, task_context.workspace_path(record), cfg, worktree) if base else []


def sensitive_shown(record: State | None, ctx: Context) -> list[dict[str, Any]]:
    try:
        return _sensitive_of(record, ctx)
    except FactoryError:  # showing a task never fails for this
        return []


def wait_approval(task_id: str, timeout: float, ctx: Context) -> dict[str, Any]:
    """Wait until every sensitive category the task touches is approved (`pending: true` on timeout).
    While it waits the record says so, so the board can show the person that the agent is stuck on it."""
    if not 0 <= timeout <= review_status.WAIT_MAX_SECONDS:
        raise FactoryError("usage_error",
                           f"wait timeout must be between 0 and {review_status.WAIT_MAX_SECONDS} seconds",
                           EXIT_USAGE)
    task_catalog.started_task(task_id, ctx)

    def mark(until: str | None) -> None:
        def apply(state: State) -> State:
            state["approval_wait"] = {"until": until} if until else None
            return state
        ctx.store.update_task(task_id, apply, "approval_wait")

    deadline = time.monotonic() + timeout
    waiting = False
    try:
        while True:
            found = _sensitive_of(ctx.store.read_task(task_id), ctx)
            todo = [c for c in found if c["state"] != sensitive.APPROVED]
            if not todo or time.monotonic() >= deadline:
                break
            if not waiting:
                waiting = True
                mark(iso(time.time() + timeout))
            time.sleep(min(WAIT_APPROVAL_POLL, max(0.0, deadline - time.monotonic())))
    finally:
        if waiting:
            mark(None)
    data: dict[str, Any] = {"task": task_id, "sensitive": found, "pending": bool(todo)}
    if todo:
        data["next_step"] = f"swfactory task wait {task_id} --approval --timeout 1800 --json"
    return data


def approve_category(task_id: str, category: str, note_text: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Record the person's explicit approval of a sensitive category for this task, independent of
    and in addition to the design approval. It covers the files that trigger the category, as they are
    at the workspace's HEAD, and ends when one of them changes. Approving again replaces the entry.
    A category not in the config, or that the task does not touch, is refused."""
    _, record = task_catalog.started_task(task_id, ctx)
    cfg = task_context.task_config(ctx)
    categories = cfg["approvals"]["categories"]
    if category not in categories:
        known = ", ".join(sorted(categories)) or "none"
        raise FactoryError("category_unknown", f"no approval category '{category}' in .factory/config.toml "
                           f"(known: {known})", EXIT_PRECONDITION)
    found = {c["category"]: c for c in _sensitive_of(record, ctx)}
    if category not in found:
        touched = ", ".join(sorted(found)) or "none"
        raise FactoryError("category_not_touched", f"{task_id} does not touch the sensitive category '{category}' "
                           f"(it touches: {touched}): an approval would cover nothing", EXIT_PRECONDITION,
                           next="approve a category the change touches, or wait until the agent changes its files")
    cwd, matched = task_context.workspace_path(record), found[category]["files"]
    raw_head = git.head(cwd)
    head = raw_head or "HEAD"
    entry: CategoryApproval = {
        "category": category, "approved_at": now(), "note": note_text, "commit": raw_head,
        "files": matched, "digest": sensitive.files_digest(git.blob_ids(head, matched, cwd)),
    }
    uncommitted = sorted(set(matched) & {p for kind in git.uncommitted(cwd) for p in kind})
    replaced = False

    def apply(state: State) -> State:
        nonlocal replaced
        task_states.require(state, task_views.ACTIVE, "approve a category for")
        others = [e for e in state.get("category_approvals") or [] if e.get("category") != category]
        replaced = len(others) != len(state.get("category_approvals") or [])
        state["category_approvals"] = [*others, entry]
        return state

    updated = ctx.store.update_task(task_id, apply, "category_approved")
    warnings = [f"{', '.join(uncommitted)} not committed yet: the approval covers the committed version"
                ] if uncommitted else []
    return {"task": task_id, "approval": entry, "replaced": replaced,
            "category_approvals": updated["category_approvals"]}, warnings
