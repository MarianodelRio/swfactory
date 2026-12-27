"""Merge checks and polling cache for ready-to-merge tasks on the board."""

from __future__ import annotations

import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from swfactory.app import task_catalog, task_merges
from swfactory.app.task_context import Context
from swfactory.core.output import FactoryError, mask_secrets
from swfactory.store.state import State, iso

CI_WORKERS = 3  # `gh` calls at once
MERGE_WAIT_SECONDS = 15.0  # how long GitHub's answer on a ready-to-merge task's PR is reused

# When GitHub was last asked whether a ready-to-merge task's PR is merged, and why it could not be.
_merge_checks: dict[tuple[str, str], tuple[float, str, str | None]] = {}  # (monotonic, iso time, error)


def prune(root: str, task_ids: Any) -> None:
    """Forget merge checks for tasks this repository no longer has."""
    for key in [k for k in _merge_checks if k[0] == root and k[1] not in task_ids]:
        _merge_checks.pop(key, None)


def _waits_for_merge(record: State | None) -> bool:
    """A task ready to merge, with an open pull request: only these are asked to GitHub at the fast pace."""
    pull_request = record.get("pull_request") if record else None
    return bool(record and record["state"] == "to_merge" and pull_request and pull_request.get("number")
                and not pull_request.get("closed"))


def check_merge(ctx: Context, task_id: str) -> tuple[dict[str, Any], list[str]]:
    """Ask GitHub about the task's pull request now and remember what happened, `gh` failing included."""
    key = (str(ctx.store.root), task_id)
    try:
        found = task_merges.check_pull_request(task_id, ctx)
    except FactoryError as exc:
        _merge_checks[key] = (time.monotonic(), iso(time.time()), mask_secrets(exc.message))
        raise
    _merge_checks[key] = (time.monotonic(), iso(time.time()), None)
    return found


def watch_merges(ctx: Context, catalog: Mapping[str, Mapping[str, Any]] | None = None) -> list[str]:
    """Notice a merge on GitHub soon: ask about each ready-to-merge task's pull request when its last
    answer is `MERGE_WAIT_SECONDS` old. One call per task at a time, never for any other task."""
    root, now_ = str(ctx.store.root), time.monotonic()
    due: list[str] = []
    tasks = catalog if catalog is not None else task_catalog.catalog(ctx, sync=False)
    for task_id in tasks:
        cached = _merge_checks.get((root, task_id))
        stale = cached is None or now_ - cached[0] >= MERGE_WAIT_SECONDS
        if stale and _waits_for_merge(ctx.store.read_task(task_id)):
            due.append(task_id)

    def ask(task_id: str) -> list[str]:
        try:
            return check_merge(ctx, task_id)[1]
        except FactoryError:
            return []  # remembered: the card says it cannot check

    if not due:
        return []
    with ThreadPoolExecutor(max_workers=CI_WORKERS) as pool:
        return [w for found in pool.map(ask, due) for w in found]


def merge_wait(ctx: Context, task_id: str, record: State | None) -> dict[str, Any] | None:
    """What the card says of a task waiting for its merge: when GitHub was last asked and, if it could
    not be, why."""
    if not _waits_for_merge(record):
        return None
    cached = _merge_checks.get((str(ctx.store.root), task_id))
    return {"checked_at": cached[1] if cached else None, "error": cached[2] if cached else None}
