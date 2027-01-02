"""Merge checks and polling cache for ready-to-merge tasks on the board."""

from __future__ import annotations

import time
from collections.abc import Collection, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import merges as task_merges
from swfactory.app.task_context import Context
from swfactory.core import system
from swfactory.core.output import FactoryError, redact_secrets
from swfactory.store.state import State, iso

MERGE_WORKERS = 3  # `gh` calls at once
MERGE_WAIT_SECONDS = 15.0  # how long GitHub's answer on a ready-to-merge task's PR is reused

# When GitHub was last asked whether a ready-to-merge task's PR is merged, and why it could not be.
_merge_checks: dict[tuple[str, str], tuple[float, str, str | None]] = {}  # (monotonic, iso time, error)
_merge_error_codes: dict[tuple[str, str], str] = {}
# Cached `(json_stamp, waits_for_merge)` per task so non-waiting tasks are not re-parsed every poll.
_watch_states: dict[tuple[str, str], tuple[tuple[int, int] | None, bool]] = {}


def prune(root: str, task_ids: Collection[str], done_ids: Iterable[str] = ()) -> None:
    """Forget merge checks for tasks that left the catalog or are done."""
    done = set(done_ids)
    for key in [k for k in list(_merge_checks) if k[0] == root and (k[1] not in task_ids or k[1] in done)]:
        _merge_checks.pop(key, None)
        _merge_error_codes.pop(key, None)
    for key in [k for k in list(_watch_states) if k[0] == root and k[1] not in task_ids]:
        _watch_states.pop(key, None)


def watched(ctx: Context) -> set[str]:
    """The tasks GitHub has been asked about here."""
    root = str(ctx.store.root)
    return {task_id for found, task_id in list(_merge_checks) if found == root}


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
        _merge_checks[key] = (time.monotonic(), iso(time.time()), redact_secrets(exc.message))
        _merge_error_codes[key] = exc.code
        raise
    _merge_checks[key] = (time.monotonic(), iso(time.time()), None)
    _merge_error_codes.pop(key, None)
    return found


def _needs_watch(ctx: Context, task_id: str, records: Mapping[str, State | None] | None) -> bool:
    if records is not None and task_id in records:
        return _waits_for_merge(records[task_id])
    key = (str(ctx.store.root), task_id)
    json_stamp = system.file_stamp(ctx.store.root / f"{task_id}.json")
    if json_stamp is None and system.file_stamp(ctx.store.root / f"{task_id}.events.jsonl") is None:
        _watch_states[key] = (None, False)
        return False
    cached = _watch_states.get(key)
    if json_stamp is not None and cached is not None and cached[0] == json_stamp:
        return cached[1]
    waits = _waits_for_merge(ctx.store.read_task(task_id))
    _watch_states[key] = (json_stamp, waits)
    return waits


def watch_merges(ctx: Context, catalog: Mapping[str, Mapping[str, Any]] | None = None,
                 records: Mapping[str, State | None] | None = None) -> tuple[int, list[str]]:
    """Notice a merge on GitHub soon: ask about each ready-to-merge task's pull request when its last
    answer is `MERGE_WAIT_SECONDS` old. One call per task at a time, never for any other task.
    Returns how many were asked, and warnings."""
    root, now_ = str(ctx.store.root), time.monotonic()
    due: list[str] = []
    tasks = catalog if catalog is not None else task_catalog.catalog(ctx, sync=False)
    for task_id in tasks:
        cached = _merge_checks.get((root, task_id))
        stale = cached is None or now_ - cached[0] >= MERGE_WAIT_SECONDS
        if stale and _needs_watch(ctx, task_id, records):
            due.append(task_id)

    def ask(task_id: str) -> list[str]:
        try:
            return check_merge(ctx, task_id)[1]
        except FactoryError:
            return []  # remembered: the card says it cannot check

    if not due:
        return 0, []
    with ThreadPoolExecutor(max_workers=MERGE_WORKERS) as pool:
        return len(due), [w for found in pool.map(ask, due) for w in found]


def next_watch_due(root: str, records: Mapping[str, State | None], now: float) -> float:
    """Earliest monotonic time a ready-to-merge pull request should be asked again.
    `now` when one is already due; inf when none is waiting."""
    nxt = float("inf")
    for task_id, record in records.items():
        if not _waits_for_merge(record):
            continue
        cached = _merge_checks.get((root, task_id))
        if cached is None:
            return now
        nxt = min(nxt, cached[0] + MERGE_WAIT_SECONDS)
    return nxt


def results(root: str) -> dict[str, tuple[str | None, str | None]]:
    """The last merge-check outcome `(error, error_code)` per task, without timestamps."""
    return {
        task_id: (entry[2], _merge_error_codes.get((r, task_id)))
        for (r, task_id), entry in list(_merge_checks.items())
        if r == root
    }


def merge_wait(ctx: Context, task_id: str, record: State | None) -> dict[str, Any] | None:
    """What the card says of a task waiting for its merge: when GitHub was last asked and, if it could
    not be, why."""
    if not _waits_for_merge(record):
        return None
    key = (str(ctx.store.root), task_id)
    cached = _merge_checks.get(key)
    data: dict[str, Any] = {"checked_at": cached[1] if cached else None, "error": cached[2] if cached else None}
    if cached and cached[2] is not None and (code := _merge_error_codes.get(key)):
        data["error_code"] = code
    return data
