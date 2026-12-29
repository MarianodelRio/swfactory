"""Task merge detection and recording.

Raises FactoryError with these codes:
- not_merged (EXIT_PRECONDITION): `task merged` for a task that is neither waiting to be merged nor done.
"""

from __future__ import annotations

from collections.abc import Container
from pathlib import Path
from typing import Any

from swfactory.adapters import git, github, hosts
from swfactory.app import task_context, workspaces
from swfactory.app.quick import records as quick_records
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import cleanup as task_cleanup
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import task_states
from swfactory.store.state import State, now


def _merged(record: State, base: str, cwd: Path) -> str | None:
    """When the task's last commit reached the base branch (local or remote), or None if it has not
    (a squashed or rebased merge has not: the pull request's state tells those). Now if git cannot
    tell, or for a task without commits of its own, which has no merge to date."""
    ws = record.get("workspace")
    branch = ws.get("branch") if ws else None
    commits = record.get("commits") or []
    tip = branch if branch and git.ref_exists(branch, cwd) else (commits[-1] if commits else None)
    if not tip:
        return None
    targets = [ref for ref in (f"origin/{base}", base) if git.ref_exists(ref, cwd)]
    found = next((ref for ref in targets if git.is_ancestor(tip, ref, cwd)), None)
    if not found:
        return None
    return (git.merged_at(tip, found, cwd) if record.get("commits") else None) or now()


def _pull_request_state(record: State, ctx: Context) -> dict[str, Any] | None:
    return task_remote_checks.pr_call(record, lambda number: github.pr_state(number, ctx.main_checkout))


def _merge_status(record: State, base: str | None, ctx: Context,
                  ask: bool = True) -> tuple[bool, str | None, bool]:
    """(merged, when, pull request closed without merging) for a finished task: merged if its pull
    request is (GitHub knows about squash and rebase merges) or if its commits are in the base."""
    state = _pull_request_state(record, ctx) if ask else None
    if state and state.get("state") == "MERGED":
        return True, state.get("mergedAt") or now(), False
    if base and (when := _merged(record, base, ctx.main_checkout)):
        return True, when, False
    return False, None, bool(state and state.get("state") == "CLOSED")


def record_merges(ctx: Context, watched: Container[str] = ()) -> list[str]:
    """Move each `to_merge` task whose work reached the base branch to `done`. A task finished
    before `to_merge` existed (`done` without `merged_at`) gets its merge date, or goes back to
    `to_merge` if it is not merged yet. Returns warnings (never raises for one task). `watched` are
    tasks whose open pull request the caller has just asked GitHub about: only git is asked here."""
    warnings: list[str] = []
    if ctx.base() is None:
        return [f"cannot check which tasks are merged: {ctx.base_error()}"] + task_cleanup.retry_cleanups(ctx)
    for task_id in ctx.store.task_ids():
        record = ctx.store.read_task(task_id)
        if record is None or not (record["state"] == "to_merge"
                                  or (record["state"] == "done" and not record.get("merged_at"))):
            continue
        pull_request = record.get("pull_request")
        asked = (task_id in watched and record["state"] == "to_merge" and pull_request is not None
                 and not pull_request.get("closed"))
        try:
            merged, when, closed = _merge_status(record, ctx.base(), ctx, ask=not asked)
        except FactoryError as exc:
            warnings.append(f"cannot tell whether {task_id} is merged: {exc.message}")
            continue
        warnings += apply_merge(task_id, record["state"], merged, when, closed, ctx)
    warnings += quick_records.record_merges(ctx)
    warnings += task_cleanup.retry_cleanups(ctx)
    return warnings


def check_pull_request(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Ask GitHub now whether the pull request of a `to_merge` task was merged, and record the merge
    (or its closing) if so. Only GitHub's answer moves the task: a missing or failing `gh` raises
    (`gh_unavailable`, `gh_failed`, `gh_timeout`) and changes nothing."""
    record = ctx.store.read_task(task_id)
    pull_request = record.get("pull_request") if record else None
    if record is None or record["state"] != "to_merge" or not pull_request or not pull_request.get("number"):
        raise FactoryError("precondition_failed", f"{task_id} is not waiting for a pull request to be merged",
                           EXIT_PRECONDITION)
    number = int(pull_request["number"])
    found = github.pr_state(number, ctx.main_checkout)
    state = found.get("state")
    merged, closed = state == "MERGED", state == "CLOSED"
    warnings = apply_merge(task_id, "to_merge", merged, (found.get("mergedAt") or now()) if merged else None,
                           closed, ctx) if merged or closed != bool(pull_request.get("closed")) else []
    return {"task": task_id, "pull_request": number, "state": state, "merged": merged}, warnings


class _ChangedMeanwhile(Exception):
    """The task left the expected state before its merge could be recorded."""


def apply_merge(task_id: str, state: str, merged: bool, when: str | None, closed: bool,
                ctx: Context) -> list[str]:
    def apply(current: State) -> State:
        if current["state"] != state:
            raise _ChangedMeanwhile  # something else changed it: nothing is written
        if merged:
            if current["state"] == "to_merge":
                current = task_states.transition(current, "merged")
            current["merged_at"] = when
        elif current["state"] == "done":
            current = task_states.transition(current, "unmerged")
        if (pr := current.get("pull_request")):
            pr["closed"] = closed
        return current

    previous = ctx.store.read_task(task_id)
    prev_pr = previous.get("pull_request") if previous else None
    if merged:
        event = "merged"
    elif state == "done" or (prev_pr.get("closed", False) if prev_pr else False) != closed:
        event = "awaiting_merge" if state == "done" else "pr_closed"
    else:
        return []
    try:
        record = ctx.store.update_task(task_id, apply, event)
    except _ChangedMeanwhile:
        current = ctx.store.read_task(task_id)
        if not merged or current is None or current["state"] == "done":
            return []  # whoever recorded it also tidied up
        return [f"the work of {task_id} was merged, but the task is {current['state']} now, so the merge is not "
                f"recorded; check it with swfactory task show {task_id}"]
    workspace = record.get("workspace")
    task = task_catalog.catalog(ctx, sync=False).get(task_id)
    warnings = []
    if workspace and task:
        warnings += hosts.update_card(workspaces.path_of(workspace), task_id, task["title"], record["state"] or "",
                                      task_cards.card_detail(record))
    if merged and state == "to_merge":
        warnings += _after_merge(task_id, record, ctx)
    return warnings


def _after_merge(task_id: str, record: State, ctx: Context) -> list[str]:
    """Tidy up after a merge: delete the remote branch, and retire idle agents and remove the
    workspace and local branch when `git.cleanup` is on."""
    warnings: list[str] = []
    ws = record.get("workspace")
    branch = ws.get("branch") if ws else None
    if branch and git.ref_exists(f"origin/{branch}", ctx.main_checkout):
        try:
            git.delete_remote_branch(branch, ctx.main_checkout)
        except FactoryError as exc:
            warnings.append(f"the remote branch {branch} was not deleted: {exc.message}")
    if task_context.task_config(ctx)["git"]["cleanup"]:
        warnings += task_cleanup.try_auto_cleanup(task_id, ctx)
    if warnings:
        task_cleanup.record_merge_warnings(task_id, warnings, ctx)
    return warnings


def mark_merged(task_id: str, ctx: Context, confirm: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Mark a `to_merge` task as `done` when git or GitHub confirms the merge, or with `confirm`
    when the Factory cannot see it (for example squashed without `gh`). On a task already `done`
    it changes nothing."""
    task, record = task_catalog.started_task(task_id, ctx)
    if record["state"] == "done":
        return {"task": task_id, "state": "done", "already": True}, []
    if record["state"] != "to_merge":
        raise FactoryError("not_merged", f"{task_id} is {record['state']}, not waiting to be merged",
                           EXIT_PRECONDITION)
    pr_state = _pull_request_state(record, ctx)
    pr_merged = (pr_state.get("mergedAt") or now()) if pr_state and pr_state.get("state") == "MERGED" else None
    base = ctx.base()
    git_merged = _merged(record, base, ctx.main_checkout) if base else None
    when = pr_merged or git_merged
    if not when:
        if not confirm:
            pr = record.get("pull_request")
            if pr_state and pr_state.get("state") in ("OPEN", "CLOSED"):
                detail = f"PR #{pr['number']} is {str(pr_state['state']).lower()}" if pr else "its PR is not merged"
            elif pr:
                detail = f"PR #{pr['number']} could not be checked"
            else:
                detail = "no merged PR was found"
            where = f"and the branch is not in {base}" if base else "and the base branch is unknown"
            raise FactoryError(
                "not_merged",
                f"{task_id} is not shown as merged ({detail} {where})",
                EXIT_PRECONDITION,
                next=f"merge it first, or run swfactory task merged {task_id} --confirm only if it was "
                     "squashed or rebased outside GitHub",
            )
        when = now()
    return {"task": task_id, "state": "done"}, apply_merge(task_id, "to_merge", True, when, False, ctx)
