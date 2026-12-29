"""In-memory board snapshot cache and ETag hashing."""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
import time
from collections.abc import Callable
from typing import Any

from swfactory.core.output import mask_secrets

CACHE_SECONDS = 2.0  # a snapshot older than this is recomputed behind the next request
WAIT_SECONDS = 5.0  # how long a poll after an action waits for a running refresh before serving the last board
UNSHOWN = {
    "generated_at", "minutes_since_checkpoint", "last_activity", "active", "checked_at", "as_of", "last_tick_at",
}


def _without(value: Any, keys: set[str]) -> Any:
    """`value` without those keys at any depth: what the ETag is made of, so a clock or a terminal
    write alone does not make the page download and parse the board again."""
    if isinstance(value, dict):
        return {k: _without(v, keys) for k, v in value.items() if k not in keys}
    return [_without(v, keys) for v in value] if isinstance(value, list) else value


def _hash_parts(value: Any, parts: list[str]) -> None:
    """Collect canonical string tokens for `value` excluding `UNSHOWN` keys without allocating copies."""
    if isinstance(value, dict):
        parts.append("{")
        for k, v in value.items():
            if k not in UNSHOWN:
                parts.append(f"{k}:")
                _hash_parts(v, parts)
        parts.append("}")
    elif isinstance(value, list):
        parts.append("[")
        for item in value:
            _hash_parts(item, parts)
        parts.append("]")
    else:
        parts.append(repr(value))


class Snapshot:
    """The last board computed, served at once and recomputed behind a request when it is old: one
    computation at a time, and none without a request. Only the first request, and the one after an
    action (`invalidate`), wait for one."""

    def __init__(self, compute: Callable[[bool], dict[str, Any]], interval: float = CACHE_SECONDS,
                 clock: Callable[[], float] = time.monotonic, wait_timeout: float = WAIT_SECONDS,
                 on_error: Callable[[str], Any] | None = None) -> None:
        self._compute = compute  # its argument: whether the periodic jobs may run too
        self._interval, self._clock, self._wait_timeout = interval, clock, wait_timeout
        self._on_error = on_error
        self._done = threading.Condition()
        self._data: dict[str, Any] | None = None
        self._shown: dict[str, Any] | None = None
        self._body, self._body_gz, self._etag, self._at = b"", b"", "", 0.0
        self._wanted, self._built = 0, 0  # actions so far, and how many the body has seen
        self._running = False
        self._jobs = False  # whether the board kept was computed with the periodic jobs
        self._thread: threading.Thread | None = None

    def _ensure_ready(self, bounded: bool = True) -> None:
        """Called holding `self._done`. Waits on first load or invalidation (once a board exists, at
        most `wait_timeout` when `bounded`); refreshes in background if stale."""
        deadline = time.monotonic() + self._wait_timeout
        while self._data is None or self._built < self._wanted:
            if self._running:
                if bounded and self._data is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    self._done.wait(timeout=remaining)
                else:
                    self._done.wait()
            elif self._data is None:
                self._first()
            else:
                self._start()
        if not self._running and self._clock() - self._at > self._interval:
            self._start()

    def get(self) -> tuple[bytes, str]:
        """(JSON body, its ETag). Raises only while there is no board at all."""
        with self._done:
            self._ensure_ready()
            return self._body, self._etag

    def get_encoded(self, accept_gzip: bool = False) -> tuple[bytes, str, bool]:
        """(JSON or gzip body, its ETag, is_gzip). Raises only while there is no board at all."""
        with self._done:
            self._ensure_ready()
            if accept_gzip:
                return self._body_gz, self._etag, True
            return self._body, self._etag, False

    def data(self, fresh: bool = False, *, with_jobs: bool = False) -> dict[str, Any]:
        """The last board dict computed. With `fresh`, a board older than the interval is recomputed
        and waited for by this caller only: polls meanwhile get the last body at once. `with_jobs` also
        recomputes the first board, which was built without the periodic jobs. A `fresh` caller (the
        Pilot engine, never a poll) waits as long as the refresh takes: it never decides on an old board."""
        with self._done:
            self._ensure_ready(bounded=not fresh)
            if fresh and ((with_jobs and not self._jobs) or self._clock() - self._at > self._interval):
                if not self._running:
                    self._start()
                while self._running:
                    self._done.wait()
            assert self._shown is not None
            return self._shown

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
        self._store(data, data, seen, jobs=False)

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
                err = mask_secrets(f"{type(exc).__name__}: {exc}")
                if self._on_error is not None:
                    self._on_error(f"board refresh: {err}")
                data = self._data or {}
                shown = {**data, "refresh_error": err}
            with self._done:
                self._store(data, shown, seen, jobs=True)
        finally:  # whatever happened, `get()` must not wait for a refresh that is gone
            with self._done:
                if self._running:
                    self._running, self._built = False, seen  # the old board stays; no retry loop
                    self._done.notify_all()

    def _store(self, data: dict[str, Any], shown: dict[str, Any], seen: int, *, jobs: bool) -> None:
        """Called holding the condition."""
        body = json.dumps(shown).encode("utf-8")
        parts: list[str] = []
        _hash_parts(shown, parts)
        self._data, self._shown, self._jobs = data, shown, jobs
        self._body = body
        self._body_gz = gzip.compress(body, compresslevel=1)
        self._etag = f'"{hashlib.sha256(chr(0).join(parts).encode("utf-8")).hexdigest()[:32]}"'
        self._at, self._built, self._running = self._clock(), seen, False
        self._done.notify_all()
