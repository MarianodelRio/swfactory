"""Command specification types and shared CLI helpers."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NoReturn

from swfactory import design, design_model, paths
from swfactory.output import Compact
from swfactory.state import TaskStore
from swfactory.task_context import Context

TASK_ID = "CHG-1.1"

Result = tuple[Mapping[str, Any], list[str]]
Handler = Callable[[argparse.Namespace], Result]


class UsageError(Exception):
    def __init__(self, message: str, next: str | None = None) -> None:
        super().__init__(message)
        self.next = next


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(f"{self.prog}: {message}", f"{self.prog} --help")


def change_id(value: str) -> str:
    value = design.full_id(value)
    if not design_model.CHANGE_ID.match(value):
        raise argparse.ArgumentTypeError(f"'{value}' is not a change id (CHG-N)")
    return value


def task_id(value: str) -> str:
    return design.full_id(value)


def task_ids(value: str) -> list[str]:
    return [task_id(part) for part in value.split(",") if part.strip()]


def state_dir() -> Path:
    """The shared state folder, after checking that this process can reach it (see `paths.require_state`)."""
    paths.require_state()
    return paths.state_dir()


def task_context() -> Context:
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


@dataclass(frozen=True, kw_only=True)
class Group:
    name: str
    help: str
    commands: tuple[Command | Group, ...]
    common_flags: bool = False


@dataclass(frozen=True)
class Legacy:
    """Temporary wrapper for unmigrated top-level CLI slots."""

    build: Callable[[Any, Callable[[Any, str, str, str], Parser]], None]
    handlers: Mapping[str, Handler]
    rules: tuple[tuple[str, Callable[[argparse.Namespace], object], str], ...] = ()
    markdown: Mapping[str, Callable[[dict[str, Any]], str]] = field(default_factory=dict)
