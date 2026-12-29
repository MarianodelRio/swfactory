"""Per-operation read-only memoisation scope for pure git ref queries."""

from __future__ import annotations

import contextvars
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")

_HEAD_RE = re.compile(r"(?<![/A-Za-z0-9_.-])HEAD(?![A-Za-z0-9_.-])")


@dataclass
class _Scope:
    lock: threading.Lock = field(default_factory=threading.Lock)
    values: dict[tuple[Any, ...], Any] = field(default_factory=dict)


_SCOPE: contextvars.ContextVar[_Scope | None] = contextvars.ContextVar("git_read_scope", default=None)


def active() -> bool:
    """Whether a `reading()` scope is currently active in this context."""
    return _SCOPE.get() is not None


@contextmanager
def reading() -> Iterator[None]:
    """Memoise pure git ref queries within this block; nested scopes reuse the outer one.

    The scope's dict is guarded by a lock so it is safe to share across threads (for example via
    `contextvars.copy_context()`). Never enter around anything that commits, fetches, pushes,
    merges, checks out, or writes state.
    """
    if _SCOPE.get() is not None:
        yield
        return
    token = _SCOPE.set(_Scope())
    try:
        yield
    finally:
        _SCOPE.reset(token)


def _names_head(arg: str) -> bool:
    return arg.startswith("@") or "@{" in arg or bool(_HEAD_RE.search(arg))


def _cwd_key(cwd: Path | None) -> str:
    return str((cwd if cwd is not None else Path.cwd()).resolve())


def memo(fn: str, args: tuple[Any, ...], cwd: Path | None, compute: Callable[[], T],
         *, per_cwd: bool | None = None) -> T:
    """Return a memoised answer for `(fn, args, cwd)` when inside `reading()`, else call `compute()`."""
    scope = _SCOPE.get()
    if scope is None:
        return compute()
    scoped_cwd = _cwd_key(cwd) if (per_cwd if per_cwd is not None else any(_names_head(str(a)) for a in args)) else None
    key = (fn, args, scoped_cwd)
    with scope.lock:
        if key in scope.values:
            found = scope.values[key]
            return list(found) if isinstance(found, list) else found  # type: ignore[return-value]
    value = compute()
    stored = list(value) if isinstance(value, list) else value
    with scope.lock:
        existing = scope.values.setdefault(key, stored)
    return list(existing) if isinstance(existing, list) else existing  # type: ignore[return-value]
