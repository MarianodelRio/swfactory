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
in `<name>.holder`, only to name them in messages. Exclusive verifies take `verify.lock` in the order
they asked: each waiter has a ticket in `verify-queue/` (`<pid>-<random>.json` with its number) and holds an
OS lock on the matching `.lock` for as long as it waits, so the ticket of a dead process shows as free and
is skipped. `.verify-queue.mutex` guards the numbering and every look at the queue. `landing.lock` is
the turn to merge a pull request: one per repository, so what is merged was tested on top of the base
as it is.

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
import uuid
from collections.abc import Callable, Iterator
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
    """Hold the lock all exclusive verifies share, first come first served: wait up to
    `VERIFY_WAIT_SECONDS` for the holder and everyone who asked before, saying on stderr who is
    ahead and the position in the queue."""
    path = root / "locks" / "verify.lock"
    deadline = time.monotonic() + VERIFY_WAIT_SECONDS
    notice = time.monotonic()
    with _ticket(root, task_id) as (number, leave):
        while True:
            with system.exclusive_lock(_queue_mutex(root)):
                ahead = [t for t in _tickets(root, prune=True) if t["number"] < number]
            if not ahead:
                with system.try_lock(path) as held:
                    if held:
                        with _holding(path, task_id):
                            leave()  # only now, so there is never a moment with neither
                            yield
                        return
            holder = _holder(path) or (ahead[0] if ahead else {})
            since = holder.get("started_at") or holder.get("asked_at") or "unknown"
            who = f"{holder.get('task', 'another task')} (since {since})"
            current = time.monotonic()
            if current >= deadline:
                message = (f"gave up after {VERIFY_WAIT_SECONDS / 60:g} minutes waiting for the verify of {who}: "
                           "verify again when it has finished")
                raise FactoryError("verify_busy", message, EXIT_PRECONDITION,
                                   next=f"swfactory task verify {task_id}, after the other verify ends")
            if current >= notice:
                print(mask_secrets(f"waiting for the verify of {who}, position {len(ahead) + 1} in the queue"),
                      file=sys.stderr, flush=True)
                notice = current + VERIFY_NOTICE_SECONDS
            _sleep(VERIFY_POLL_SECONDS)


def verify_queue(root: Path) -> dict[str, Any]:
    """Who holds the shared verify lock and who waits for it, in order:
    `{"holder": {"task", "since"} | None, "waiting": [{"task", "since"}, ...]}`. Reads a few small
    files and probes OS locks; no subprocess. Never raises for an unreadable queue."""
    empty: dict[str, Any] = {"holder": None, "waiting": []}
    path = root / "locks" / "verify.lock"
    if not path.exists() and not _queue(root).is_dir():
        return empty
    holder = None
    try:
        with system.exclusive_lock(_queue_mutex(root)):
            if path.exists():
                with system.try_lock(path) as free:
                    found = {} if free else _holder(path)  # a holder file of a free lock is a leftover
                if found.get("task"):
                    holder = {"task": found["task"], "since": found.get("started_at")}
            tickets = _tickets(root)
    except OSError:
        return empty
    waiting = [{"task": t.get("task"), "since": t.get("asked_at")} for t in tickets
               if holder is None or t.get("task") != holder["task"]]
    return {"holder": holder, "waiting": waiting}


def verify_places(root: Path) -> dict[str, dict[str, Any]]:
    """`verify_queue` by task, as `verify_lock` in `task show`, `status` and the board shows it:
    `{"state": "running", "since"}` or `{"state": "queued", "position", "behind", "since"}`
    (`behind`: the task right ahead, absent if unknown)."""
    queue = verify_queue(root)
    places: dict[str, dict[str, Any]] = {}
    ahead = None
    if holder := queue["holder"]:
        ahead = holder["task"]
        places[ahead] = {"state": "running", "since": holder["since"]}
    for position, waiter in enumerate(queue["waiting"], start=1):
        places[waiter["task"]] = {"state": "queued", "position": position,
                                  **({"behind": ahead} if ahead else {}), "since": waiter["since"]}
        ahead = waiter["task"]
    return places


@contextlib.contextmanager
def _ticket(root: Path, task_id: str) -> Iterator[tuple[int, Callable[[], None]]]:
    """A place at the end of the shared verify queue: yields its number and a way to leave the
    queue early. It is left in any case when the block ends."""
    queue = _queue(root)
    stem = f"{os.getpid()}-{uuid.uuid4().hex}"
    ticket, alive = queue / f"{stem}.json", queue / f"{stem}.lock"

    def leave() -> None:
        with system.exclusive_lock(_queue_mutex(root)), contextlib.suppress(OSError):
            ticket.unlink(missing_ok=True)

    try:
        with system.try_lock(alive):  # a new name: always free
            try:
                with system.exclusive_lock(_queue_mutex(root)):
                    number = 1 + max((t["number"] for t in _tickets(root, prune=True)), default=0)
                    _write(ticket, {"number": number, "task": task_id, "pid": os.getpid(), "asked_at": state.now()})
                yield number, leave
            finally:
                leave()
    finally:
        with contextlib.suppress(OSError):  # after closing it, as Windows cannot remove an open file
            alive.unlink(missing_ok=True)


def _tickets(root: Path, prune: bool = False) -> list[dict[str, Any]]:
    """The tickets of live waiters, oldest first; with `prune`, the dead ones are removed. Only
    under the queue mutex, so two probes never mistake each other for the owner."""
    live = []
    for path in _queue(root).glob("*.json"):
        alive = path.with_suffix(".lock")
        try:
            ticket = _read(path)
            dead = not alive.exists()
            if not dead:
                with system.try_lock(alive) as free:
                    dead = free
        except OSError:  # Windows: something else has it open; it still counts next time
            continue
        if not dead and ticket and isinstance(ticket.get("number"), int):
            live.append(ticket)
        elif prune:
            for leftover in (path, alive):
                with contextlib.suppress(OSError):
                    leftover.unlink(missing_ok=True)
    return sorted(live, key=lambda t: t["number"])


def _queue(root: Path) -> Path:
    return root / "locks" / "verify-queue"


def _queue_mutex(root: Path) -> Path:
    return root / "locks" / ".verify-queue.mutex"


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
