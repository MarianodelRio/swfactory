"""The locks in `.factory/state/locks/` (environments and verifies): the only code that writes them.

A declared `[[environments]]` entry that several tasks share (a local Docker Compose stack, a
shared dev database) is held by at most one task at a time: hard mutual exclusion, not a
throttle. `<root>/locks/<environment>.json` (`root` is the state directory) holds
`{"holder_task_id", "acquired_at", "heartbeat_at", "ttl_seconds"}`; a lock whose `heartbeat_at`
is more than `ttl_seconds` old is stale and the next `acquire` takes it over.

Writers take turns on `.<environment>.mutex` (`system.exclusive_lock`, as `store/state.py` does), so
read-check-write is race-safe; the file itself is written to a temp file in the same directory
and moved into place with `system.replace`, so a reader never sees half a lock. The text still
goes through `mask_secrets` like every other write, although a task id and an environment name
are not expected to hold secrets.

`task verify` uses OS locks instead (`system.try_lock`), which a killed process cannot leave
behind: `verify-<task>.lock` so a task's verify never overlaps itself, and one lock per slot when
`[verify]` limits how many tasks verify at once (`max_parallel`, or `exclusive` for one): `verify.lock`
is the first, so an older swfactory is respected, then `verify-2.lock`... Who holds each is written next to it,
in `<name>.holder`, to name them in messages; a verify also writes there the check it runs, since
when and how long it usually takes (`verify_step`), which is what `verify_places` shows. Limited
verifies take a slot in the order they asked, only the oldest waiter taking a free one: each waiter
has an entry in `verify-queue/` (`<pid>-<random>.json` with its number) and holds an OS lock on the
matching `.lock` for as long as it waits, so the entry of a dead process shows as free and is
skipped. `.verify-queue.mutex` guards the numbering, every look at the queue and at the holders, and
the taking of a slot. `landing.lock` is the turn to merge a
pull request: one per repository, so what is merged was tested on top of the base as it is.

Raises FactoryError with these codes:
- invalid_environment (EXIT_USAGE): the name is not a plain file name ([A-Za-z0-9._-], no
  leading dot), so it cannot escape the locks directory.
- verify_running (EXIT_PRECONDITION): this task's verify is already running.
- verify_busy (EXIT_PRECONDITION): no verify slot was free for this task at the limit.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError, mask_secrets
from swfactory.store import state

DEFAULT_TTL_SECONDS = 900
VERIFY_WAIT_SECONDS = 3600.0  # how long a verify waits for a slot
VERIFY_NOTICE_SECONDS = 60.0  # how often it says who it is waiting for
VERIFY_POLL_SECONDS = 1.0
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SLOT = re.compile(r"verify-(\d+)\.(lock|holder)")  # of the second slot onwards


def _sleep(seconds: float) -> None:
    """Waiting for a verify slot (a seam the tests replace without touching other waits)."""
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
    with contextlib.ExitStack() as stack:
        held = stack.enter_context(system.try_lock(path))
        if not held:  # it may only be `verify_places` probing it, which it does under the queue mutex
            with system.exclusive_lock(_queue_mutex(root)):
                held = stack.enter_context(system.try_lock(path))
        if not held:
            holder = _holder(path)
            message = (f"a verify of {task_id} is already running (pid {holder.get('pid', 'unknown')}, since "
                       f"{holder.get('started_at', 'unknown')}): wait for it to finish")
            raise FactoryError("verify_running", message, EXIT_PRECONDITION,
                               next=f"once it ends, read its result: swfactory task show {task_id}")
        with _holding(path, task_id):
            yield


def verify_step(root: Path, task_id: str, step: str | None = None, expected: float | None = None,
                rest: float | None = None) -> None:
    """Say that the holder of `task_id`'s lock is a verify and, with `step` (an execution id), that
    it runs it from now: `expected` is how long it usually takes and `rest` the ones after it, when
    known. Only the verify process calls it, while it holds `task_verify`."""
    path = root / "locks" / f"verify-{task_id}.holder"
    data = {**_holder(path), "task": task_id, "pid": os.getpid(), "verify": True}
    if step is not None:
        data.update(step=step.removeprefix("check:").removeprefix("ac:").removeprefix("verification:"),
                    step_started_at=state.now(), expected_seconds=expected, rest_seconds=rest)
    _write(path, data)


@contextlib.contextmanager
def shared_verify(root: Path, task_id: str, expected: float | None = None, slots: int = 1) -> Iterator[None]:
    """Hold one of the `slots` locks that limited verifies share, first come first served: wait up
    to `VERIFY_WAIT_SECONDS` for a free one and for everyone who asked before, saying on stderr who
    is ahead and the position in the queue. `expected` is how long the verify usually takes, when
    known, for those who wait behind."""
    paths = [_slot(root, number) for number in range(1, slots + 1)]
    deadline = time.monotonic() + VERIFY_WAIT_SECONDS
    notice = time.monotonic()
    with _place(root, task_id, expected, slots) as (number, leave):
        while True:
            with contextlib.ExitStack() as stack:
                path = None
                with system.exclusive_lock(_queue_mutex(root)):  # so no probe makes a free slot look taken
                    ahead = [t for t in _waiters(root, prune=True) if t["number"] < number]
                    if not ahead:
                        path = next((p for p in paths if stack.enter_context(system.try_lock(p))), None)
                if path is not None:
                    with _holding(path, task_id):
                        leave()  # only now, so there is never a moment with neither
                        yield
                    return
            holders = [data for data in map(_holder, paths) if data] or ahead[:1]
            who = " and ".join(f"{h.get('task', 'another task')} "
                               f"(since {h.get('started_at') or h.get('asked_at') or 'unknown'})"
                               for h in holders) or "another task"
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
    """Who holds the verify slots and who waits for one, in order: `{"holder": {"task", "since"} |
    None, "holders": [{"task", "since"}, ...], "waiting": [{"task", "since"}, ...]}` (`holder`: the
    one in the lowest slot). Reads a few small files and probes OS locks; no subprocess. Never
    raises for an unreadable queue."""
    holders, entries, _ = _verifies(root)
    shown = [{"task": h["task"], "since": h.get("started_at")} for h in holders]
    held = {h["task"] for h in holders}
    return {"holder": shown[0] if shown else None, "holders": shown,
            "waiting": [{"task": t.get("task"), "since": t.get("asked_at")} for t in entries
                        if t.get("task") not in held]}


def verify_places(root: Path) -> dict[str, dict[str, Any]]:
    """The verifies running or waiting now, by task, as `verify_lock` in `task show`, `status` and
    the board shows them: `{"state": "running", "since"}` or `{"state": "queued", "position",
    "behind", "since"}` (`behind`: the task right ahead, absent if unknown). When known, running
    ones also have `step` (the check), `elapsed_seconds` and `expected_seconds` (of that step) and
    `eta_seconds` (until the verify ends); queued ones `expected_seconds` (their whole verify) and
    `eta_seconds` (the work ahead, divided by the slots). Elapsed time and ETA are in whole minutes,
    so that the board does not change at every read."""
    holders, entries, running = _verifies(root)
    places: dict[str, dict[str, Any]] = {}
    for task, data in running.items():
        places[task] = {"state": "running", "since": data.get("started_at"), **_progress(data)}
    ahead, work = None, 0.0
    work_known = True
    for holder in holders:
        ahead = holder["task"]
        own = places.get(ahead) or {"state": "running"}
        places[ahead] = {**own, "since": holder.get("started_at")}
        left = own.get("eta_seconds")
        work_known, work = work_known and left is not None, work + float(left or 0)
    held = {h["task"] for h in holders}
    waiting = [t for t in entries if t.get("task") not in held]
    for position, waiter in enumerate(waiting, start=1):
        task, expected = waiter["task"], _seconds(waiter.get("expected_seconds"))
        slots = max(1, int(_seconds(waiter.get("slots")) or 1))
        places[task] = {"state": "queued", "position": position, **({"behind": ahead} if ahead else {}),
                        "since": waiter.get("asked_at"),
                        **({"expected_seconds": round(expected)} if expected is not None else {}),
                        **({"eta_seconds": _minutes_up(work / slots)} if work_known else {})}
        ahead = task
        work_known, work = work_known and expected is not None, work + (expected or 0)
    return places


def _verifies(root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """The holders of the slots, in slot order, the queue's entries and, by task, the holder file of
    every task whose verify runs. A holder file of a free lock is a leftover."""
    locks = root / "locks"
    numbered = sorted((int(m[1]), p) for p in locks.glob("verify-*.lock") if (m := SLOT.fullmatch(p.name)))
    slots = [p for p in (_slot(root, 1), *(p for _, p in numbered)) if p.exists()]
    own = [p for p in locks.glob("verify-*.holder") if not SLOT.fullmatch(p.name)]
    if not slots and not own and not _queue(root).is_dir():
        return [], [], {}
    holders, running = [], {}
    try:
        with system.exclusive_lock(_queue_mutex(root)):
            for path in slots:
                with system.try_lock(path) as free:
                    found = {} if free else _holder(path)
                if found.get("task"):
                    holders.append(found)
            for file in own:
                with system.try_lock(file.with_suffix(".lock")) as free:
                    found = {} if free else _holder(file)
                if found.get("verify") and found.get("task"):
                    running[found["task"]] = found
            entries = _waiters(root)
    except OSError:
        return [], [], {}
    return holders, entries, running


def _progress(data: dict[str, Any]) -> dict[str, Any]:
    """The step keys of `verify_places` from a task's holder file."""
    if not data.get("step"):
        return {}
    shown: dict[str, Any] = {"step": data["step"]}
    try:
        elapsed = max(0.0, (state.parse(state.now()) - state.parse(data["step_started_at"])).total_seconds())
    except (KeyError, TypeError, ValueError):
        return shown
    shown["elapsed_seconds"] = int(elapsed // 60) * 60
    expected, rest = _seconds(data.get("expected_seconds")), _seconds(data.get("rest_seconds"))
    if expected is not None:
        shown["expected_seconds"] = round(expected)
        if rest is not None:
            shown["eta_seconds"] = _minutes_up(max(0.0, expected - elapsed) + rest)
    return shown


def _seconds(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _minutes_up(seconds: float) -> int:
    return math.ceil(seconds / 60) * 60


@contextlib.contextmanager
def _place(root: Path, task_id: str, expected: float | None = None,
           slots: int = 1) -> Iterator[tuple[int, Callable[[], None]]]:
    """A place at the end of the verify queue: yields its number and a way to leave the
    queue early. It is left in any case when the block ends."""
    queue = _queue(root)
    stem = f"{os.getpid()}-{uuid.uuid4().hex}"
    entry, alive = queue / f"{stem}.json", queue / f"{stem}.lock"

    def leave() -> None:
        with system.exclusive_lock(_queue_mutex(root)), contextlib.suppress(OSError):
            entry.unlink(missing_ok=True)

    try:
        with system.try_lock(alive):  # a new name: always free
            try:
                with system.exclusive_lock(_queue_mutex(root)):
                    number = 1 + max((t["number"] for t in _waiters(root, prune=True)), default=0)
                    _write(entry, {"number": number, "task": task_id, "pid": os.getpid(), "asked_at": state.now(),
                                   "expected_seconds": expected, "slots": slots})
                yield number, leave
            finally:
                leave()
    finally:
        with contextlib.suppress(OSError):  # after closing it, as Windows cannot remove an open file
            alive.unlink(missing_ok=True)


def _waiters(root: Path, prune: bool = False) -> list[dict[str, Any]]:
    """The entries of live waiters, oldest first; with `prune`, the dead ones are removed. Only
    under the queue mutex, so two probes never mistake each other for the owner."""
    live = []
    for path in _queue(root).glob("*.json"):
        alive = path.with_suffix(".lock")
        try:
            entry = _read(path)
            dead = not alive.exists()
            if not dead:
                with system.try_lock(alive) as free:
                    dead = free
        except OSError:  # Windows: something else has it open; it still counts next time
            continue
        if not dead and entry and isinstance(entry.get("number"), int):
            live.append(entry)
        elif prune:
            for leftover in (path, alive):
                with contextlib.suppress(OSError):
                    leftover.unlink(missing_ok=True)
    return sorted(live, key=lambda t: t["number"])


def _slot(root: Path, number: int) -> Path:
    return root / "locks" / ("verify.lock" if number == 1 else f"verify-{number}.lock")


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
def publishing(root: Path, task_id: str) -> Iterator[bool]:
    """Take `task_id`'s publish lock without waiting and yield whether it was free. A publish (and so a
    merge) and a rework of the same task hold it, so neither happens during the other."""
    with system.try_lock(root / "locks" / f"publish-{task_id}.lock") as free:
        yield free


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


def landing_holder(root: Path) -> dict[str, Any] | None:
    """The live holder of `landing.lock`, read from `landing.holder` without taking the lock."""
    data = _read(root / "locks" / "landing.holder")
    if not data or not data.get("task"):
        return None
    pid = data.get("pid")
    if not isinstance(pid, int) or system.process_start(pid) is None:
        return None
    return data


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
