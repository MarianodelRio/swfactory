"""In-memory board snapshot cache and ETag hashing."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from typing import Any

from swfactory.core.output import mask_secrets

CACHE_SECONDS = 2.0  # a snapshot older than this is recomputed behind the next request
UNSHOWN = {"generated_at", "minutes_since_checkpoint", "last_activity", "active"}  # the page never prints them


def _without(value: Any, keys: set[str]) -> Any:
    """`value` without those keys at any depth: what the ETag is made of, so a clock or a terminal
    write alone does not make the page download and parse the board again."""
    if isinstance(value, dict):
        return {k: _without(v, keys) for k, v in value.items() if k not in keys}
    return [_without(v, keys) for v in value] if isinstance(value, list) else value


class Snapshot:
    """The last board computed, served at once and recomputed behind a request when it is old: one
    computation at a time, and none without a request. Only the first request, and the one after an
    action (`invalidate`), wait for one."""

    def __init__(self, compute: Callable[[bool], dict[str, Any]], interval: float = CACHE_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._compute = compute  # its argument: whether the periodic jobs may run too
        self._interval, self._clock = interval, clock
        self._done = threading.Condition()
        self._data: dict[str, Any] | None = None
        self._body, self._etag, self._at = b"", "", 0.0
        self._wanted, self._built = 0, 0  # actions so far, and how many the body has seen
        self._running = False
        self._thread: threading.Thread | None = None

    def get(self) -> tuple[bytes, str]:
        """(JSON body, its ETag). Raises only while there is no board at all."""
        with self._done:
            while self._data is None or self._built < self._wanted:
                if self._running:
                    self._done.wait()
                elif self._data is None:
                    self._first()
                else:
                    self._start()
            if not self._running and self._clock() - self._at > self._interval:
                self._start()
            return self._body, self._etag

    def invalidate(self) -> None:
        with self._done:
            self._wanted += 1

    def close(self) -> None:
        if self._thread:
            self._thread.join(timeout=10)

    def _first(self) -> None:
        self._running, seen = True, self._wanted
        self._done.release()
        try:
            data = self._compute(False)
        except BaseException:
            self._done.acquire()
            self._running = False
            self._done.notify_all()
            raise
        self._done.acquire()
        self._store(data, data, seen)

    def _start(self) -> None:
        self._running = True
        self._thread = threading.Thread(target=self._refresh, args=(self._wanted,), daemon=True)
        self._thread.start()

    def _refresh(self, seen: int) -> None:
        try:
            try:
                data = self._compute(True)
                shown = data
            except Exception as exc:  # keep the last good board and say why it is old
                data = self._data or {}
                shown = {**data, "refresh_error": mask_secrets(f"{type(exc).__name__}: {exc}")}
            with self._done:
                self._store(data, shown, seen)
        finally:  # whatever happened, `get()` must not wait for a refresh that is gone
            with self._done:
                if self._running:
                    self._running, self._built = False, seen  # the old board stays; no retry loop
                    self._done.notify_all()

    def _store(self, data: dict[str, Any], shown: dict[str, Any], seen: int) -> None:
        """Called holding the condition."""
        stable = json.dumps(_without(shown, UNSHOWN))
        self._data, self._body = data, json.dumps(shown).encode("utf-8")
        self._etag = f'"{hashlib.sha256(stable.encode("utf-8")).hexdigest()[:32]}"'
        self._at, self._built, self._running = self._clock(), seen, False
        self._done.notify_all()
