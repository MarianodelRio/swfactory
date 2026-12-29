"""Task branch updates, pushes, and repository syncing.

Raises FactoryError with these codes:
- workspace_not_clean (EXIT_PRECONDITION): `task update` with uncommitted changes (or a merge in progress).
- workspace_missing (EXIT_PRECONDITION): `task update` when the workspace no longer exists.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.app import sync, task_context
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import evidence as task_evidence
from swfactory.app.task import merges as task_merges
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import locks
from swfactory.store.state import State


def update(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Fetch and merge the base branch into the task's branch (never a rebase). Conflicts are left
    in progress for the person or the lead; approvals and task state are not touched."""
    _, record = task_catalog.started_task(task_id, ctx)
    cwd = task_context.workspace_path(record) if record.get("workspace") else None
    if cwd is None or not cwd.is_dir():
        raise FactoryError("workspace_missing", f"{task_id} has no workspace to update", EXIT_PRECONDITION)
    with locks.task_verify(ctx.store.root, task_id):  # not while a verify runs in this worktree
        return _update(task_id, record, cwd, ctx)


def _update(task_id: str, record: State, cwd: Path, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    base = ctx.base_or_raise()
    changed, _untracked = git.uncommitted(cwd)
    if changed or git.ref_exists("MERGE_HEAD", cwd):
        raise FactoryError("workspace_not_clean", f"the workspace of {task_id} has uncommitted changes: commit or "
                           "discard them (or finish the merge) before updating", EXIT_PRECONDITION, changed[:20])
    warnings = sync.fetch(ctx.main_checkout, ctx.store.root, force=True)
    ref = git.base_ref(base, cwd)
    before = git.run(["rev-parse", "HEAD"], cwd)
    conflicts = git.merge(ref, cwd)
    head = git.run(["rev-parse", "HEAD"], cwd)
    if head != before and record["state"] in ("in_review", "to_merge"):
        warnings.append(f"{task_id} is {record['state']} and its branch moved: the checks and reviews recorded "
                        "so far ran on the previous commit")
    data: dict[str, Any] = {"task": task_id, "base": ref, "conflicts": conflicts,
                            "commit": None if conflicts else head,
                            "behind": git.behind(base, cwd)}
    if not conflicts:
        data["freshness"] = task_evidence.task_freshness(
            record, task_context.task_config(ctx), ctx, fallback=before)
        if data["freshness"] and data["freshness"]["kind"] in ("code", "overlap"):
            warnings.append(data["freshness"]["summary"])
    if conflicts:
        then = "publish" if record["state"] == "to_merge" else "verify"  # a finished task is tested by publish
        data["next"] = ("resolve the conflicts, `git add` the files, `git commit`, "
                        f"then run swfactory task {then} {task_id} again")
    return data, warnings


def push_quietly(branch: str, ctx: Context) -> list[str]:
    """Push the task branch so it is visible on the remote (at claim) and backed up (at finish);
    a failure is only a warning."""
    if not git.has_remote("origin", ctx.main_checkout):
        return []
    try:
        git.push_branch(branch, ctx.main_checkout)
    except FactoryError as exc:
        return [f"the branch {branch} was not pushed: {exc.message}"]
    return []


def sync_repo(ctx: Context, force: bool = True) -> list[str]:
    """Fetch origin, bring the local base branch up to date (see swfactory.app.sync) and record the
    tasks whose work is now merged."""
    warnings = sync.refresh(ctx.main_checkout, ctx.store.root, ctx.base(), force)
    return warnings + task_merges.record_merges(ctx) + task_remote_checks.record_deploys(ctx)


def sync_command(ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """`swfactory sync`: fetch, update the base branch and report where it stands."""
    warnings = sync_repo(ctx)
    base = ctx.base()
    data: dict[str, Any] = {"base": base, "head": None}
    if base:
        if git.ref_exists(base, ctx.main_checkout):
            data["head"] = git.run(["rev-parse", base], ctx.main_checkout)
        else:
            warnings.append(f"the base branch {base} does not exist here: set [git] base in .factory/config.toml")
    return data, warnings
