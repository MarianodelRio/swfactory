"""Exclusive per-environment locks in `.factory/state/locks/`: the only code that writes them.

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

Raises FactoryError with this code:
- invalid_environment (EXIT_USAGE): the name is not a plain file name ([A-Za-z0-9._-], no
  leading dot), so it cannot escape the locks directory.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from swfactory import state, system
from swfactory.output import EXIT_USAGE, FactoryError, mask_secrets

DEFAULT_TTL_SECONDS = 900
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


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
        beat = datetime.strptime(lock["heartbeat_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        ttl = float(lock["ttl_seconds"])
    except (KeyError, TypeError, ValueError):
        return True
    current = datetime.strptime(state.now(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return (current - beat).total_seconds() > ttl


def _write(path: Path, lock: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(mask_secrets(json.dumps(lock, indent=2, ensure_ascii=False)) + "\n")
            file.flush()
            os.fsync(file.fileno())
        system.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
