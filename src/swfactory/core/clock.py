"""Times as swfactory writes them: UTC, one text format."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

STAMP = "%Y-%m-%dT%H:%M:%SZ"  # how every stored and shown time is written (UTC)


def now() -> str:
    return datetime.now(UTC).strftime(STAMP)


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime(STAMP)


def parse(timestamp: str) -> datetime:
    """The reverse of `iso`; ValueError for text written any other way."""
    return datetime.strptime(timestamp, STAMP).replace(tzinfo=UTC)


def parse_time(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime, or None."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)
