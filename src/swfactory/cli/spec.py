"""Command specification types and shared CLI helpers."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NoReturn

from swfactory.core.output import Compact
from swfactory.domain import design_model
from swfactory.store import paths
from swfactory.store.state import TaskStore

if TYPE_CHECKING:
    from swfactory.app.task_context import Context

TASK_ID = "CHG-1.1"

Result = tuple[Mapping[str, Any], list[str]]
Handler = Callable[[argparse.Namespace], Result]


class UsageError(Exception):
    def __init__(
        self,
        message: str,
        next: str | None = None,
        code: str = "usage_error",
        *,
        parser: Parser | None = None,
        raw_message: str = "",
    ) -> None:
        super().__init__(message)
        self.next = next
        self.code = code
        self.parser = parser
        self.raw_message = raw_message


class Parser(argparse.ArgumentParser):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.visible_verbs: tuple[str, ...] = ()

    def error(self, message: str) -> NoReturn:
        raise UsageError(f"{self.prog}: {message}", f"{self.prog} --help", parser=self, raw_message=message)


def change_id(value: str) -> str:
    value = design_model.full_id(value)
    if not design_model.CHANGE_ID.match(value):
        raise argparse.ArgumentTypeError(f"'{value}' is not a change id (CHG-N)")
    return value


def task_id(value: str) -> str:
    return design_model.full_id(value)


def task_ids(value: str) -> list[str]:
    return [task_id(part) for part in value.split(",") if part.strip()]


def state_dir() -> Path:
    """The shared state folder, after checking that this process can reach it (see `paths.require_state`)."""
    paths.require_state()
    return paths.state_dir()


def task_context() -> Context:
    from swfactory.app.task_context import Context

    return Context(paths.main_checkout(), TaskStore(state_dir()))


@dataclass(frozen=True)
class Arg:
    flags: tuple[str, ...]
    options: Mapping[str, Any]


def arg(*flags: str, **options: Any) -> Arg:
    return Arg(flags, options)


@dataclass(frozen=True)
class OneOf:
    args: tuple[Arg, ...]
    required: bool = False


@dataclass(frozen=True)
class Rule:
    wrong: Callable[[argparse.Namespace], object]
    message: str


@dataclass(frozen=True, kw_only=True)
class Command:
    name: str
    help: str
    handler: Handler
    examples: tuple[tuple[str, ...], ...]
    args: tuple[Arg | OneOf, ...] = ()
    rules: tuple[Rule, ...] = ()
    compact: Compact = Compact()
    markdown: Callable[[dict[str, Any]], str] | None = None
    markdown_unless_full: bool = False
    line: Callable[[dict[str, Any]], str | None] | None = None
    output: Literal["data", "exit_code", "silent"] = "data"
    hidden: bool = False


@dataclass(frozen=True, kw_only=True)
class Group:
    name: str
    help: str
    commands: tuple[Command | Group, ...]
    hidden: bool = False
