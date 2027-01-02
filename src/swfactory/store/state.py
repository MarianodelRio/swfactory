"""Task state files in `.factory/state/`: the only code that writes them.

Everything written goes through `redact_secrets`.
Per task: `<task>.json` (current state, replaced atomically), `<task>.events.jsonl` (append-only
history; each event carries the resulting state, so a corrupted JSON is rebuilt from the last
readable event, and `by`, who triggered it), `<task>.lock` (the claim) and `.<task>.mutex`, the file
writers lock to take turns (an exclusive lock that works on Linux, macOS and Windows).

Raises FactoryError with these codes:
- task_claimed (EXIT_CONFLICT): the claim file already exists.
- not_claimed (EXIT_PRECONDITION): reassigning a claim that does not exist.
- state_corrupted (EXIT_ERROR): the JSON is unreadable and no event can rebuild it.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import threading
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import Any, cast

from swfactory.core import system
from swfactory.core.clock import iso as iso
from swfactory.core.clock import now as now
from swfactory.core.clock import parse as parse
from swfactory.core.output import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_PRECONDITION,
    EXIT_USAGE,
    FactoryError,
    redact_secrets,
)
from swfactory.domain.task_states import State as State

# Every task state a task can show: the two computed ones (no state file yet) and those in
# `task_states.TRANSITIONS`.
TASK_STATES = ("pending", "ready", "in_progress", "in_review", "blocked", "interrupted", "to_merge", "done")


def empty_state(task_id: str) -> State:
    """A task state with every field and nothing recorded yet."""
    return {
        "task": task_id,
        "state": None,
        "blocked_reason": None,
        "blocked_from": None,
        # {"provider", "window", "resets_at", "account", "seen_at"} while blocked by a usage limit,
        # and the last such limit the task came back from. Older records lack both.
        "limit": None,
        "limit_ack": None,
        "workspace": None,
        "attempts": [],
        "last_checkpoint": None,
        "acceptance": {},
        "checks": None,
        "reviews": [],
        "review_runs": [],
        "sessions": [],
        "notes": [],
        "memory": None,
        "commits": [],
        "pull_request": None,
        "merged_at": None,
        # Per declared environment name -> {"status", "sha", "checked_at", "source"}: the last
        # observed result of that environment's `deploy_check`. Never written except by that
        # check's own output; swfactory never deploys anything itself.
        "deploy": {},
        # [{"category", "approved_at", "note"}]: explicit extra approvals for repo-declared
        # sensitive categories (`approvals.categories` in config), independent of and in
        # addition to the task's design approval.
        "category_approvals": [],
        # [{"round", "at", "feedback", "attempt", "commit"}]: the person's requests for changes on
        # the finished task. Older records lack it: read it with `.get("rework") or []`.
        "rework": [],
    }


TASK_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # one path component, never `..`
_entered_at_lock = threading.Lock()
_entered_at_cache: dict[tuple[str, str], tuple[int, int, str | None]] = {}
_task_cache_lock = threading.Lock()
_task_cache: dict[tuple[str, str], tuple[tuple[str, int, int], State | None]] = {}


def prune_entered_at(root: Path, keep_ids: Collection[str], drop_ids: Collection[str] = ()) -> None:
    """Forget cached `entered_at` entries for tasks that left the catalog or are done."""
    root_key = str(root)
    keep = set(keep_ids)
    drop = set(drop_ids)
    with _entered_at_lock:
        for key in [k for k in _entered_at_cache if k[0] == root_key and (k[1] not in keep or k[1] in drop)]:
            _entered_at_cache.pop(key, None)


class TaskStore:
    def __init__(self, root: Path, actor: dict[str, str] | None = None) -> None:
        """`actor` is written as `by` on every event: by default the agent run in SWFACTORY_RUN, else the CLI."""
        self.root = root
        run = os.environ.get("SWFACTORY_RUN")
        self.actor = actor or ({"via": "agent", "run": run} if run else {"via": "cli"})

    def _file(self, task_id: str, suffix: str, prefix: str = "") -> Path:
        """`<root>/<prefix><task_id><suffix>`, refusing an id that is not a plain file name (`../x`, `a/b`)."""
        if not TASK_FILE_NAME.fullmatch(task_id):
            raise FactoryError("invalid_task_id", f"not a task id: {task_id!r}", EXIT_USAGE)
        base = os.path.normpath(self.root)
        path = os.path.normpath(os.path.join(base, f"{prefix}{task_id}{suffix}"))
        sep = "" if base.endswith(os.sep) else os.sep
        if not path.startswith(base + sep):
            raise FactoryError("invalid_task_id", f"not a task id: {task_id!r}", EXIT_USAGE)
        return Path(path)

    def _json(self, task_id: str) -> Path:
        return self._file(task_id, ".json")

    def _events(self, task_id: str) -> Path:
        return self._file(task_id, ".events.jsonl")

    def _claim(self, task_id: str) -> Path:
        return self._file(task_id, ".lock")

    def task_ids(self) -> list[str]:
        """Recorded task ids in sorted order (empty when the state directory does not exist)."""
        if not self.root.is_dir():
            return []
        return [path.name.removesuffix(".events.jsonl") for path in sorted(self.root.glob("*.events.jsonl"))]

    def read_task(self, task_id: str) -> State | None:
        """The current state, rebuilt from the events if the JSON is missing or corrupted; None if
        the task has no state at all."""
        json_path = self._json(task_id)
        key = (str(self.root), task_id)
        try:
            st = json_path.stat()
        except FileNotFoundError:
            try:
                dir_st = self.root.stat()
            except FileNotFoundError:
                with _task_cache_lock:
                    _task_cache.pop(key, None)
                return None
            absent_stamp = ("absent", dir_st.st_mtime_ns, 0)
            with _task_cache_lock:
                hit = _task_cache.get(key)
                if hit is not None and hit[0] == absent_stamp:
                    return None
            try:
                ev_st = self._events(task_id).stat()
            except FileNotFoundError:
                with _task_cache_lock:
                    _task_cache[key] = (absent_stamp, None)
                return None
            if ev_st.st_size == 0:
                with _task_cache_lock:
                    _task_cache.pop(key, None)
                return None
        else:
            json_stamp = ("json", st.st_mtime_ns, st.st_size)
            with _task_cache_lock:
                hit = _task_cache.get(key)
                if hit is not None and hit[0] == json_stamp and hit[1] is not None:
                    return cast(State, dict(hit[1]))
            try:
                state: State = json.loads(system.read_text(json_path))
                with _task_cache_lock:
                    _task_cache[key] = (json_stamp, state)
                return cast(State, dict(state))
            except FileNotFoundError:
                if not self._events(task_id).exists() or self._events(task_id).stat().st_size == 0:
                    with _task_cache_lock:
                        _task_cache.pop(key, None)
                    return None
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
        with self._locked(task_id):
            state = self.rebuild_from_events(task_id)
            self._write_json(task_id, state)
        return state

    def update_task(self, task_id: str, fn: Callable[[State], State], event: str) -> State:
        """Lock, read, apply `fn`, log `event` and write atomically. If `fn` raises, nothing changes.
        The event goes first, so the events are never behind the JSON."""
        with self._locked(task_id) as log:
            current = self._load(task_id)
            updated = fn(copy.deepcopy(current))
            if not self._ends_with_newline(self._events(task_id)):
                log.write("\n")  # a crash left half a line: keep it apart from this event
            line = {"at": now(), "event": event, "by": self.actor, "state": updated}
            log.write(redact_secrets(json.dumps(line)) + "\n")
            log.flush()
            os.fsync(log.fileno())
            self._write_json(task_id, updated)
        return updated

    @staticmethod
    def _ends_with_newline(path: Path) -> bool:
        with path.open("rb") as file:
            if file.seek(0, os.SEEK_END) == 0:
                return True
            file.seek(-1, os.SEEK_END)
            return file.read(1) == b"\n"

    def rebuild_from_events(self, task_id: str) -> State:
        path = self._events(task_id)
        lines = path.read_bytes().splitlines() if path.exists() else []
        for line in reversed(lines):
            try:
                state: State = json.loads(line.decode("utf-8"))["state"]
                return state
            except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError):
                continue
        message = f"{self._json(task_id)} is unreadable and has no events to rebuild it"
        raise FactoryError("state_corrupted", message, EXIT_ERROR)

    def entered_at(self, task_id: str) -> str | None:
        """When the task entered its current `(state, blocked_reason)`, cached by `(mtime, size)`."""
        path = self._events(task_id)
        cache_key = (str(self.root), task_id)
        try:
            st = path.stat()
        except OSError:
            with _entered_at_lock:
                _entered_at_cache.pop(cache_key, None)
            return None
        with _entered_at_lock:
            cached = _entered_at_cache.get(cache_key)
            if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                return cached[2]
        entered = self._scan_entered_at_tail(path)
        with _entered_at_lock:
            _entered_at_cache[cache_key] = (st.st_mtime_ns, st.st_size, entered)
        return entered

    @staticmethod
    def _scan_entered_at_tail(path: Path) -> str | None:
        target: tuple[Any, Any] | None = None
        entered: str | None = None
        try:
            for raw in system.iter_tail_lines(path):
                try:
                    entry = json.loads(raw.decode("utf-8"))
                    st_obj = entry["state"]
                    key = (st_obj["state"], st_obj.get("blocked_reason"))
                    at = entry.get("at")
                except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError):
                    continue
                if target is None:
                    if key[0] is None:
                        return None
                    target = key
                elif key != target:
                    break
                if isinstance(at, str):
                    entered = at
        except OSError:
            return None
        return entered

    def create_claim(self, task_id: str, attempt: int) -> None:
        """Create the claim with its content in one step: a hard link fails if the claim exists."""
        claim = self._claim(task_id)
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = system.temp_file(self.root, redact_secrets(json.dumps({"attempt": attempt, "at": now()})))
        try:
            os.link(tmp, claim)
        except FileExistsError as exc:
            raise FactoryError("task_claimed", f"{task_id} is already claimed", EXIT_CONFLICT) from exc
        finally:
            tmp.unlink()

    def read_claim(self, task_id: str) -> dict[str, Any] | None:
        path = self._claim(task_id)
        try:
            claim: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            return claim
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise FactoryError(
                "state_corrupted",
                f"{path} is unreadable",
                EXIT_ERROR,
                next=f"remove {path} if no claim is running, then retry",
            ) from exc

    def has_claim(self, task_id: str) -> bool:
        return self._claim(task_id).exists()

    @contextlib.contextmanager
    def claim_lock(self, task_id: str) -> Iterator[None]:
        """Serialize `claim` attempts for `task_id` so an orphaned `.lock` can be cleared safely."""
        mutex = self._file(task_id, ".claim.mutex", prefix=".")
        self.root.mkdir(parents=True, exist_ok=True)
        with system.exclusive_lock(mutex):
            yield

    def release_claim(self, task_id: str) -> None:
        with self._locked(task_id):
            self._claim(task_id).unlink(missing_ok=True)

    def reassign_claim(self, task_id: str, attempt: int) -> None:
        """Give an existing claim to a new attempt (only `recover` does this)."""
        with self._locked(task_id):
            if not self._claim(task_id).exists():
                raise FactoryError("not_claimed", f"{task_id} has no claim to reassign", EXIT_PRECONDITION,
                                   next=f"swfactory task show {task_id}")
            system.write_atomic(self._claim(task_id), redact_secrets(json.dumps({"attempt": attempt, "at": now()})))

    def _load(self, task_id: str) -> State:
        try:
            state: State = json.loads(system.read_text(self._json(task_id)))
            return state
        except FileNotFoundError:
            if self._events(task_id).stat().st_size == 0:
                return empty_state(task_id)
            return self.rebuild_from_events(task_id)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self.rebuild_from_events(task_id)

    def _write_json(self, task_id: str, state: State) -> None:
        system.write_atomic(self._json(task_id), redact_secrets(json.dumps(state, indent=2, ensure_ascii=False)) + "\n")
        with _task_cache_lock:
            _task_cache.pop((str(self.root), task_id), None)

    @contextlib.contextmanager
    def _locked(self, task_id: str) -> Iterator[Any]:
        """The task's lock; yields its events file open for appending."""
        mutex = self._file(task_id, ".mutex", prefix=".")
        self.root.mkdir(parents=True, exist_ok=True)
        with system.exclusive_lock(mutex):
            with self._events(task_id).open("a", encoding="utf-8", newline="\n") as log:
                yield log
