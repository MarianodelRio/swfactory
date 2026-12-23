"""Times as swfactory writes them: UTC, one text format."""

from __future__ import annotations

from datetime import UTC, datetime

STAMP = "%Y-%m-%dT%H:%M:%SZ"  # how every stored and shown time is written (UTC)


def now() -> str:
    return datetime.now(UTC).strftime(STAMP)


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime(STAMP)


def parse(timestamp: str) -> datetime:
    """The reverse of `iso`; ValueError for text written any other way."""
    return datetime.strptime(timestamp, STAMP).replace(tzinfo=UTC)
