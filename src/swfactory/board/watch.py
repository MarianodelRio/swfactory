"""Background CI and code-scanning status cache for finished tasks."""

from __future__ import annotations

import functools
import time
from collections.abc import Collection, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task_context import Context
from swfactory.board import audit as board_audit
from swfactory.core.output import capture_errors
from swfactory.store.state import State

CI_WORKERS = 3  # `gh` calls at once
CI_SECONDS = 60.0  # how long a PR's CI answer is reused
# Per task: (what the answer is about, monotonic time it was asked, the answer).
_Cache = dict[tuple[str, str], tuple[tuple[str | None, str | None], float, dict[str, Any] | None]]
ci_cache: _Cache = {}
scan_cache: _Cache = {}


def prune(root: str, task_ids: Collection[str], done_ids: Iterable[str] = ()) -> None:
    """Forget CI and code-scanning entries for tasks that left the catalog or are done."""
    done = set(done_ids)
    for cache in (ci_cache, scan_cache):
        for key in [k for k in list(cache) if k[0] == root and (k[1] not in task_ids or k[1] in done)]:
            cache.pop(key, None)


def _asks_github(record: State) -> bool:
    pr = record.get("pull_request")
    return bool(record.get("published_at")) and not (pr and pr.get("closed"))


def _about(record: State) -> tuple[str | None, str | None]:
    """What an answer is about: a new publication or commit needs a new one."""
    commits = record.get("commits") or []
    return record.get("published_at"), commits[-1] if commits else None


def _fresh(cache: _Cache, key: tuple[str, str], record: State) -> bool:
    found = cache.get(key)
    return bool(found and found[0] == _about(record) and time.monotonic() - found[1] < CI_SECONDS)


def cached(cache: _Cache, ctx: Context, task_id: str, record: State) -> dict[str, Any] | None:
    """The last answer for the task's published commit, however old; never asks `gh`."""
    found = cache.get((str(ctx.store.root), task_id))
    return found[2] if found and _asks_github(record) and found[0] == _about(record) else None


def results(root: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The last CI and code-scanning answers `(about, answer)` per task, without timestamps."""
    ci_answers = {task_id: (entry[0], entry[2]) for (r, task_id), entry in list(ci_cache.items()) if r == root}
    scan_answers = {task_id: (entry[0], entry[2]) for (r, task_id), entry in list(scan_cache.items()) if r == root}
    return ci_answers, scan_answers


def ci(ctx: Context, task_id: str, record: State) -> dict[str, Any] | None:
    """The CI of a published task waiting to be merged, asked to `gh` at most once per `CI_SECONDS`
    for the same commit."""
    if not _asks_github(record):
        return None
    key = (str(ctx.store.root), task_id)
    if _fresh(ci_cache, key, record):
        return ci_cache[key][2]
    with capture_errors(functools.partial(board_audit.log_failure, ctx.store.root)):
        status = task_remote_checks.ci_status(record, ctx)
    ci_cache[key] = (_about(record), time.monotonic(), status)
    return status


def code_scanning(ctx: Context, task_id: str, record: State) -> dict[str, Any] | None:
    """The new code scanning alerts of a published task's PR, asked to `gh` at most once per `CI_SECONDS`
    for the same commit (and never when `[git] code_scanning` is `off`)."""
    if not _asks_github(record):
        return None
    key = (str(ctx.store.root), task_id)
    if _fresh(scan_cache, key, record):
        return scan_cache[key][2]
    scan = task_remote_checks.code_scanning_status(record, ctx)
    scan_cache[key] = (_about(record), time.monotonic(), scan)
    return scan


def next_ci_due(root: str, records: dict[str, Any], now: float) -> float:
    """Earliest monotonic time a to-merge task's CI or code scanning should be asked again.
    `now` when one is already due; inf when none is waiting."""
    nxt = float("inf")
    for task_id, record in records.items():
        if not record or record.get("state") != "to_merge" or not _asks_github(record):
            continue
        key = (root, task_id)
        about = _about(record)
        for cache in (ci_cache, scan_cache):
            found = cache.get(key)
            if found is None or found[0] != about:
                return now
            nxt = min(nxt, found[1] + CI_SECONDS)
    return nxt


def fetch_ci(ctx: Context, records: dict[str, Any]) -> int:
    """Ask the CI and code-scanning answers that are due, a few at a time; returns how many tasks."""
    due = []
    for task_id, record in records.items():
        key = (str(ctx.store.root), task_id)
        if (record and record["state"] == "to_merge" and _asks_github(record)
                and not (_fresh(ci_cache, key, record) and _fresh(scan_cache, key, record))):
            due.append((task_id, record))
    if due:
        with ThreadPoolExecutor(max_workers=CI_WORKERS) as pool:
            list(pool.map(lambda item: (ci(ctx, *item), code_scanning(ctx, *item)), due))
    return len(due)
