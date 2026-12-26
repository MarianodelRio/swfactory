"""Board action spec, field validators, and parameter view."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from swfactory.app import design
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_USAGE, FactoryError
from swfactory.domain import design_model
from swfactory.store import config

Result = tuple[Mapping[str, Any], list[str]]

TASK_ID = "CHG-0012-01"
CHANGE_ID = "CHG-0012"
AGENT = config.AGENT_NAMES[0]
REVIEWER = config.AGENT_NAMES[1]


@dataclass(frozen=True)
class Field:
    """One declared body field and its validator."""

    name: str
    read: Callable[[dict[str, Any]], Any]


class Params:
    """A request body seen through its action's declared fields (validated lazily on access)."""

    def __init__(self, fields: tuple[Field, ...], body: dict[str, Any]) -> None:
        self._fields = {f.name: f for f in fields}
        self._body = body
        self._cache: dict[str, Any] = {}

    def __getitem__(self, name: str) -> Any:
        if name not in self._fields:
            raise KeyError(name)
        if name not in self._cache:
            self._cache[name] = self._fields[name].read(self._body)
        return self._cache[name]

    def has(self, name: str) -> bool:
        """Return whether a declared field is present and not None in the raw body."""
        if name not in self._fields:
            raise KeyError(name)
        return self._body.get(name) is not None


@dataclass(frozen=True, kw_only=True)
class Action:
    """Declarative specification for one POST board action."""

    route: str
    fields: tuple[Field, ...]
    handler: Callable[[Params, Context], Result]
    examples: tuple[Mapping[str, Any], ...]
    locked: bool = True
    tracks_start: bool = False


def read_flag(body: dict[str, Any], field: str) -> bool:
    value = body.get(field, False)
    if not isinstance(value, bool):
        raise FactoryError("usage_error", f"'{field}' must be true or false", EXIT_USAGE)
    return value


def read_optional(body: dict[str, Any], field: str, limit: int = 2000) -> str | None:
    value = body.get(field)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise FactoryError("usage_error", f"'{field}' must be a text of at most {limit} characters", EXIT_USAGE)
    return value.strip()


def read_text(body: dict[str, Any], field: str, limit: int = 2000) -> str:
    value = read_optional(body, field, limit=limit)
    if value is None:
        raise FactoryError("usage_error", f"'{field}' is required", EXIT_USAGE)
    return value


def read_agent(body: dict[str, Any], field: str) -> str | None:
    value = read_optional(body, field)
    if value is not None and value not in config.AGENT_NAMES:
        names = " or ".join(config.AGENT_NAMES)
        raise FactoryError("usage_error", f"'{field}' must be {names}, not '{value}'", EXIT_USAGE)
    return value


def flag(name: str) -> Field:
    return Field(name, lambda body: read_flag(body, name))


def optional(name: str, limit: int = 2000) -> Field:
    return Field(name, lambda body: read_optional(body, name, limit=limit))


def text(name: str, limit: int = 2000) -> Field:
    return Field(name, lambda body: read_text(body, name, limit=limit))


def raw_text(name: str) -> Field:
    def _read(body: dict[str, Any]) -> str:
        value = body.get(name)
        if not isinstance(value, str):
            raise FactoryError("usage_error", f"'{name}' is required", EXIT_USAGE)
        return value

    return Field(name, _read)


def optional_str(name: str) -> Field:
    def _read(body: dict[str, Any]) -> str | None:
        value = body.get(name)
        if value is not None and not isinstance(value, str):
            raise FactoryError("usage_error", f"'{name}' must be a text", EXIT_USAGE)
        return value

    return Field(name, _read)


def agent(name: str = "agent") -> Field:
    return Field(name, lambda body: read_agent(body, name))


def task_id(name: str = "task") -> Field:
    return Field(name, lambda body: design.full_id(read_text(body, name)))


def change_id(name: str = "change") -> Field:
    def _read(body: dict[str, Any]) -> str:
        change = design.full_id(read_text(body, name))
        if not design_model.CHANGE_ID.match(change):
            raise FactoryError("usage_error", f"'{change}' is not a change id (CHG-N)", EXIT_USAGE)
        return change

    return Field(name, _read)


def expect_event_at(name: str = "expect") -> Field:
    def _read(body: dict[str, Any]) -> str | None:
        expect = body.get(name)
        event_at = expect.get("event_at") if isinstance(expect, dict) else None
        if event_at is not None and not isinstance(event_at, str):
            raise FactoryError("usage_error", "'expect.event_at' must be a text", EXIT_USAGE)
        return event_at

    return Field(name, _read)


def unless_unconfirmed(exc: FactoryError, message: str) -> None:
    """A failed launch says what happened, except `launch_unconfirmed`, which says itself: check
    Orca, never launch again."""
    if exc.code != "launch_unconfirmed":
        exc.message = message
