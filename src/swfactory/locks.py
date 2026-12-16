"""The locks in `.factory/state/locks/` (environments and verifies): the only code that writes them.

A declared `[[environments]]` entry that several tasks share (a local Docker Compose stack, a
shared dev database) is held by at most one task at a time: hard mutual exclusion, not a
throttle. `<root>/locks/<environment>.json` (`root` is the state directory) holds
`{"holder_task_id", "acquired_at", "heartbeat_at", "ttl_seconds"}`; a lock whose `heartbeat_at`
is more than `ttl_seconds` old is stale and the next `acquire` takes it over.

Writers take turns on `.<environment>.mutex` (`system.exclusive_lock`, as `state.py` does), so
read-check-write is race-safe; the file itself is written to a temp file in the same directory
and moved into place with `system.replace`, so a reader never sees half a lock. The text still
goes through `mask_secrets` like every other write, although a task id and an environment name
are not expected to hold secrets.

`task verify` uses OS locks instead (`system.try_lock`), which a killed process cannot leave
behind: `verify-<task>.lock` so a task's verify never overlaps itself, and `verify.lock` so that
with `[verify] exclusive` only one task verifies at a time. Who holds each is written next to it,
in `<name>.holder`, only to name them in messages. `landing.lock` is the turn to merge a pull
request: one per repository, so what is merged was tested on top of the base as it is.

Raises FactoryError with these codes:
- invalid_environment (EXIT_USAGE): the name is not a plain file name ([A-Za-z0-9._-], no
  leading dot), so it cannot escape the locks directory.
- verify_running (EXIT_PRECONDITION): this task's verify is already running.
- verify_busy (EXIT_PRECONDITION): another task's verify still held `verify.lock` at the limit.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from swfactory import state, system
from swfactory.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError, mask_secrets

DEFAULT_TTL_SECONDS = 900
VERIFY_WAIT_SECONDS = 3600.0  # how long an exclusive verify waits for another task's
VERIFY_NOTICE_SECONDS = 60.0  # how often it says who it is waiting for
VERIFY_POLL_SECONDS = 1.0
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")



def _sleep(seconds: float) -> None:
    """Waiting for the shared verify lock (a seam the tests replace without touching other waits)."""
    time.sleep(seconds)

def acquire(root: Path, environment: str, task_id: str, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> bool:
    """Take the lock for `task_id` if it is free, stale or already this task's (then it is
    refreshed). False if another task holds a fresh lock."""
    path = _path(root, environment)
    with system.exclusive_lock(_mutex(root, environment)):
        current = _read(path)
        if current is not None and current.get("holder_task_id") != task_id and not _stale(current):
            return False
        stamp = state.now()
        renewing = current is not None and current.get("holder_task_id") == task_id and not _stale(current)
        acquired_at = current["acquired_at"] if renewing and current and "acquired_at" in current else stamp
        _write(path, {"holder_task_id": task_id, "acquired_at": acquired_at, "heartbeat_at": stamp,
                      "ttl_seconds": ttl_seconds})
        return True


def release(root: Path, environment: str, task_id: str) -> bool:
    """Remove the lock if `task_id` holds it; a missing or foreign lock is left alone. Whether it
    released anything."""
    path = _path(root, environment)
    with system.exclusive_lock(_mutex(root, environment)):
        current = _read(path)
        if current is None or current.get("holder_task_id") != task_id:
            return False
        path.unlink(missing_ok=True)
        return True


def heartbeat(root: Path, environment: str, task_id: str) -> bool:
    """Refresh `heartbeat_at` if `task_id` holds the lock (even a stale one nobody took over).
    Whether it refreshed anything."""
    path = _path(root, environment)
    with system.exclusive_lock(_mutex(root, environment)):
        current = _read(path)
        if current is None or current.get("holder_task_id") != task_id:
            return False
        _write(path, {**current, "heartbeat_at": state.now()})
        return True


def status(root: Path, environment: str) -> dict[str, Any] | None:
    """The lock as stored plus `environment` and `stale`; None if nobody holds it. Read-only."""
    current = _read(_path(root, environment))
    if current is None:
        return None
    return {"environment": environment, **current, "stale": _stale(current)}


@contextlib.contextmanager
def task_verify(root: Path, task_id: str) -> Iterator[None]:
    """Hold `task_id`'s verify lock for the block; refuse at once if it is already running."""
    path = root / "locks" / f"verify-{task_id}.lock"
    with system.try_lock(path) as held:
        if not held:
            holder = _holder(path)
            message = (f"a verify of {task_id} is already running (pid {holder.get('pid', 'unknown')}, since "
                       f"{holder.get('started_at', 'unknown')}): wait for it to finish")
            raise FactoryError("verify_running", message, EXIT_PRECONDITION,
                               next=f"once it ends, read its result: swfactory task show {task_id}")
        with _holding(path, task_id):
            yield


@contextlib.contextmanager
def shared_verify(root: Path, task_id: str) -> Iterator[None]:
    """Hold the lock all exclusive verifies share, waiting for its holder up to
    `VERIFY_WAIT_SECONDS` and saying on stderr who that is."""
    path = root / "locks" / "verify.lock"
    deadline = time.monotonic() + VERIFY_WAIT_SECONDS
    notice = time.monotonic()
    while True:
        with system.try_lock(path) as held:
            if held:
                with _holding(path, task_id):
                    yield
                return
        holder = _holder(path)
        who = f"{holder.get('task', 'another task')} (since {holder.get('started_at', 'unknown')})"
        current = time.monotonic()
        if current >= deadline:
            message = (f"gave up after {VERIFY_WAIT_SECONDS / 60:g} minutes waiting for the verify of {who}: "
                       "verify again when it has finished")
            raise FactoryError("verify_busy", message, EXIT_PRECONDITION,
                               next=f"swfactory task verify {task_id}, after the other verify ends")
        if current >= notice:
            print(mask_secrets(f"waiting for the verify of {who}"), file=sys.stderr, flush=True)
            notice = current + VERIFY_NOTICE_SECONDS
        _sleep(VERIFY_POLL_SECONDS)


@contextlib.contextmanager
def landing_turn(root: Path, who: str) -> Iterator[tuple[bool, dict[str, Any]]]:
    """Take the turn to land a pull request without waiting. Yields (True, {}) and holds it for the
    block, or (False, the holder as `_holding` wrote it, {} when unknown)."""
    path = root / "locks" / "landing.lock"
    with system.try_lock(path) as held:
        if not held:
            yield False, _holder(path)
            return
        with _holding(path, who):
            yield True, {}


@contextlib.contextmanager
def _holding(lock: Path, task_id: str) -> Iterator[None]:
    """Say who holds `lock` while the block runs."""
    path = lock.with_suffix(".holder")
    _write(path, {"task": task_id, "pid": os.getpid(), "started_at": state.now()})
    try:
        yield
    finally:
        with contextlib.suppress(OSError):  # a leftover is overwritten by the next holder
            path.unlink(missing_ok=True)


def _holder(lock: Path) -> dict[str, Any]:
    try:
        return _read(lock.with_suffix(".holder")) or {}
    except OSError:  # Windows: it is being replaced
        return {}


def _path(root: Path, environment: str) -> Path:
    if not NAME.fullmatch(environment):
        message = f"'{environment}' is not a usable environment name (letters, digits, '.', '_', '-')"
        raise FactoryError("invalid_environment", message, EXIT_USAGE)
    return root / "locks" / f"{environment}.json"


def _mutex(root: Path, environment: str) -> Path:
    return root / "locks" / f".{environment}.mutex"


def _read(path: Path) -> dict[str, Any] | None:
    """The stored lock; None if absent. An unreadable file (never written by `_write`, which is
    atomic) counts as no lock rather than blocking every task forever."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _stale(lock: dict[str, Any]) -> bool:
    try:
        beat = state.parse(lock["heartbeat_at"])
        ttl = float(lock["ttl_seconds"])
    except (KeyError, TypeError, ValueError):
        return True
    return (state.parse(state.now()) - beat).total_seconds() > ttl


def _write(path: Path, lock: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    system.write_atomic(path, mask_secrets(json.dumps(lock, indent=2, ensure_ascii=False)) + "\n")
