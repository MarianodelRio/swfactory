"""A usage limit in words: reset times as they are stored and as the person reads them."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from swfactory.core.clock import parse_time
from swfactory.core.languages import Said, say

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def format_reset_time(value: str | None) -> str | None:
    """A reset time as the person reads it: "13:50", with the date when it is not today."""
    moment = parse_time(value)
    if moment is None:
        return None
    local = moment.astimezone()
    if local.date() == datetime.now().astimezone().date():
        return local.strftime("%H:%M")
    return f"{MONTHS[local.month - 1].capitalize()} {local.day} {local.strftime('%H:%M')}"


def describe_say(limit: Mapping[str, Any] | None, *, labels: Mapping[str, str]) -> Said:
    """Return `{"text": ..., "msg": ...}` for a usage limit."""
    limit = limit or {}
    name = labels.get(str(limit.get("provider")), "Usage")
    until = format_reset_time(limit.get("resets_at"))
    if until:
        return say("⏸ {name} limit until {until}", name=name, until=until)
    return say("⏸ {name} limit (reset time unknown)", name=name)


def describe(limit: Mapping[str, Any] | None, *, labels: Mapping[str, str]) -> str:
    return str(describe_say(limit, labels=labels)["text"])
