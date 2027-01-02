"""In-memory KPI cache for the Team tab (`prs_merged_7d`)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from swfactory.adapters import github
from swfactory.core import clock
from swfactory.core.output import FactoryError, redact_secrets

REFRESH_SECONDS = 60.0
WINDOW_DAYS = 7
SEARCH_LIMIT = github.MERGED_PR_SEARCH_LIMIT

_lock = threading.Lock()
_samples: dict[str, dict[str, Any]] = {}


def clear() -> None:
    """Reset the in-memory KPI cache (for tests)."""
    with _lock:
        _samples.clear()


def prs_merged_7d(state_dir: Path | str) -> dict[str, Any]:
    """Return the current allowlisted `prs_merged_7d` KPI object without network I/O."""
    root = str(state_dir)
    with _lock:
        entry = _samples.get(root)
        if entry is None:
            return {"value": None, "as_of": None, "status": "unavailable"}
        return {"value": entry["value"], "as_of": entry["as_of"], "status": entry["status"]}


def results(root: str) -> tuple[int | None, str | None, str]:
    """Snapshot tuple used by `board/jobs.py` to detect KPI changes."""
    with _lock:
        entry = _samples.get(root)
        if entry is None:
            return (None, None, "unavailable")
        return (entry["value"], entry["as_of"], entry["status"])


def _count_merged_prs(items: list[dict[str, Any]], as_of: datetime) -> int:
    if len(items) >= SEARCH_LIMIT:
        raise ValueError(f"merged PR search reached limit ({SEARCH_LIMIT})")
    window_start = as_of - timedelta(days=WINDOW_DAYS)
    unique_numbers: set[int] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("merged PR item is not an object")
        number = item.get("number")
        if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
            raise ValueError("merged PR number is invalid")
        merged_at = clock.parse_time(item.get("mergedAt"))
        if merged_at is None:
            raise ValueError("merged PR mergedAt is invalid")
        if window_start <= merged_at <= as_of:
            unique_numbers.add(number)
    return len(unique_numbers)


def refresh(
    main_checkout: Path,
    state_dir: Path,
    *,
    now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
    monotonic_fn: Callable[[], float] = time.monotonic,
    fetch_fn: Callable[[str, Path], list[dict[str, Any]]] | None = None,
) -> list[str]:
    """Refresh `prs_merged_7d` at most once per `REFRESH_SECONDS`. Returns warnings on failure."""
    root = str(state_dir)
    now_mono = monotonic_fn()
    with _lock:
        entry = _samples.get(root)
        last_attempt = entry.get("last_attempt") if entry is not None else None
        if last_attempt is not None and now_mono - last_attempt < REFRESH_SECONDS:
            return []
        if entry is None:
            _samples[root] = {
                "value": None,
                "as_of": None,
                "status": "unavailable",
                "last_attempt": now_mono,
            }
        else:
            entry["last_attempt"] = now_mono

    as_of = now_fn().astimezone(UTC)
    since_date = (as_of - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    fetcher = fetch_fn or github.merged_prs_since
    try:
        items = fetcher(since_date, main_checkout)
        count = _count_merged_prs(items, as_of)
    except (FactoryError, ValueError, TypeError) as exc:
        message = exc.message if isinstance(exc, FactoryError) else str(exc)
        with _lock:
            current = _samples[root]
            if current["value"] is not None and current["as_of"] is not None:
                current["status"] = "stale"
            else:
                current["value"] = None
                current["as_of"] = None
                current["status"] = "unavailable"
        return [redact_secrets(f"prs_merged_7d: {message}")]

    as_of_str = as_of.strftime(clock.STAMP)
    with _lock:
        current = _samples[root]
        current["value"] = count
        current["as_of"] = as_of_str
        current["status"] = "current"
    return []
