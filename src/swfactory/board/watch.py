"""Background CI and code-scanning status cache for finished tasks."""

from __future__ import annotations

import functools
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from swfactory.app import task_remote_checks
from swfactory.app.task_context import Context
from swfactory.board import audit as board_audit
from swfactory.core.output import capture_errors
from swfactory.store.state import State

CI_WORKERS = 3  # `gh` calls at once
CI_SECONDS = 60.0  # how long a PR's CI answer is reused
ci_cache: dict[tuple[str, str], tuple[float, float, dict[str, Any] | None]] = {}
scan_cache: dict[tuple[str, str], tuple[float, float, dict[str, Any] | None]] = {}


def prune(root: str, task_ids: Any, done_ids: Any = ()) -> None:
    """Forget CI and code-scanning entries for tasks that left the catalog or are done."""
    done = set(done_ids)
    for cache in (ci_cache, scan_cache):
        for key in [k for k in cache if k[0] == root and (k[1] not in task_ids or k[1] in done)]:
            cache.pop(key, None)


def ci(ctx: Context, task_id: str, record: State) -> dict[str, Any] | None:
    """The CI of a published task waiting to be merged, asked to `gh` at most once per `CI_SECONDS`
    unless the task changed."""
    pr = record.get("pull_request")
    if not record.get("published_at") or (pr and pr.get("closed")):
        return None
    key, changed = (str(ctx.store.root), task_id), _state_mtime(ctx, task_id)
    cached = ci_cache.get(key)
    if cached and cached[0] == changed and time.monotonic() - cached[1] < CI_SECONDS:
        return cached[2]
    with capture_errors(functools.partial(board_audit.log_failure, ctx.store.root)):
        status = task_remote_checks.ci_status(record, ctx)
    ci_cache[key] = (changed, time.monotonic(), status)
    return status


def code_scanning(ctx: Context, task_id: str, record: State) -> dict[str, Any] | None:
    """The new code scanning alerts of a published task's PR, asked to `gh` at most once per `CI_SECONDS`
    unless the task changed (and never when `[git] code_scanning` is `off`)."""
    pr = record.get("pull_request")
    if not record.get("published_at") or (pr and pr.get("closed")):
        return None
    key, changed = (str(ctx.store.root), task_id), _state_mtime(ctx, task_id)
    cached = scan_cache.get(key)
    if cached and cached[0] == changed and time.monotonic() - cached[1] < CI_SECONDS:
        return cached[2]
    scan = task_remote_checks.code_scanning_status(record, ctx)
    scan_cache[key] = (changed, time.monotonic(), scan)
    return scan


def fetch_ci(ctx: Context, records: dict[str, Any]) -> None:
    """Ask the CI answers that are due a few at a time, so `_ci` then finds them."""
    due = [(task_id, record) for task_id, record in records.items() if record and record["state"] == "to_merge"]
    if len(due) > 1:
        with ThreadPoolExecutor(max_workers=CI_WORKERS) as pool:
            list(pool.map(lambda item: (ci(ctx, *item), code_scanning(ctx, *item)), due))


def _state_mtime(ctx: Context, task_id: str) -> float:
    try:
        return (ctx.store.root / f"{task_id}.json").stat().st_mtime
    except OSError:
        return 0.0
