"""Provider usage polling and cache for the board."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.store.state import now
from swfactory.supervisor import launcher

USAGE_SECONDS = 60.0  # how often the server asks Orca / agy for the accounts' usage
USAGE_BACKOFF_SECONDS = 300.0  # back off to 5 minutes when agy is missing or fails


def fetch_provider_usage(provider: agent_providers.AgentProvider, home: Path | None = None,
                         accounts: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if provider.usage_args:
        raw = launcher.agent_usage(provider.name)
        if raw is None:
            return None
        windows = provider.usage_windows(raw)
    else:
        windows = provider.local_usage(home or Path.home(), accounts) or {}
    if not (windows.get("session") or windows.get("weekly")):
        return None
    return {**windows, "as_of": now()}


def usage_entries(accounts: dict[str, Any], local_usage: dict[str, dict[str, Any]] | None,
                   orca_at: str | None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for provider in agent_providers.PROVIDERS:
        found = accounts.get(provider.name) or {}
        local = (local_usage or {}).get(provider.name)
        if found.get("session") or found.get("weekly"):
            entry: dict[str, Any] = {"provider": provider.name, "session": found.get("session"),
                                     "weekly": found.get("weekly"), "source": "orca", "as_of": orca_at,
                                     "usage_status": "ok"}
            if isinstance(found.get("plan"), str) and found["plan"].strip():
                entry["plan"] = found["plan"].strip()
            entries.append(entry)
        elif provider.usage_source and local and (local.get("session") or local.get("weekly")):
            entries.append({"provider": provider.name, "session": local.get("session"), "weekly": local.get("weekly"),
                            "source": provider.usage_source, "as_of": local.get("as_of"), "usage_status": "ok"})
        else:
            entries.append({"provider": provider.name, "session": None, "weekly": None, "source": None, "as_of": None,
                            "usage_status": "not_available"})
    return entries


class UsageCache:
    """Background stale-while-revalidate cache for `agy usage --json`: never blocks snapshots and
    backs off to `backoff` seconds when `agy` is missing or fails."""

    def __init__(self, fetcher: Callable[[], dict[str, Any] | None], interval: float = USAGE_SECONDS,
                 backoff: float = USAGE_BACKOFF_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._fetcher = fetcher
        self._interval, self._backoff, self._clock = interval, backoff, clock
        self._lock = threading.Lock()
        self._value: dict[str, Any] | None = None
        self._next_at = float("-inf")
        self._running = False
        self._thread: threading.Thread | None = None

    def get(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._running and self._clock() >= self._next_at:
                self._running = True
                self._thread = threading.Thread(target=self._refresh, daemon=True)
                self._thread.start()
            return self._value

    def close(self) -> None:
        thread = self._thread
        if thread:
            thread.join(timeout=10)

    def _refresh(self) -> None:
        try:
            result = self._fetcher()
        except Exception:
            result = None
        with self._lock:
            if result is not None:
                self._value = result
                self._next_at = self._clock() + self._interval
            else:
                self._next_at = self._clock() + self._backoff
            self._running = False
