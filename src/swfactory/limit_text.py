"""A usage limit in words: reset times as they are stored and as the person reads them."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from swfactory.names import NAMES

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def clock(value: str | None) -> str | None:
    """A reset time as the person reads it: "13:50", with the date when it is not today."""
    moment = parse_time(value)
    if moment is None:
        return None
    local = moment.astimezone()
    if local.date() == datetime.now().astimezone().date():
        return local.strftime("%H:%M")
    return f"{MONTHS[local.month - 1].capitalize()} {local.day} {local.strftime('%H:%M')}"


def describe(limit: dict[str, Any] | None) -> str:
    limit = limit or {}
    name = NAMES.get(str(limit.get("provider")), "Usage")
    until = clock(limit.get("resets_at"))
    return f"⏸ {name} limit until {until}" if until else f"⏸ {name} limit (reset time unknown)"
