"""Store I/O for `<state_dir>/planning.json`."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast

from swfactory.domain.records import PlanningDocument
from swfactory.store import json_file

_T = TypeVar("_T")
SCHEMA_VERSION = 1
_SHAPES: dict[str, type] = {"ideas": list, "groups": dict, "todo": list, "next_idea": int}


def file_path(state_dir: Path) -> Path:
    return state_dir / "planning.json"


def defaults() -> PlanningDocument:
    return {"schema_version": SCHEMA_VERSION, "next_idea": 1, "ideas": [], "groups": {}, "todo": []}


def read(state_dir: Path) -> PlanningDocument:
    """The whole planning document with defaults filled in; a missing file is an empty document."""
    return cast(
        PlanningDocument,
        json_file.read(
            file_path(state_dir),
            defaults=defaults,
            error_code="planning_corrupted",
            shapes=_SHAPES,
        ),
    )


def _write(state_dir: Path, data: PlanningDocument) -> None:
    json_file.write(file_path(state_dir), data)


def update(state_dir: Path, change: Callable[[PlanningDocument], _T]) -> _T:
    """Read, apply `change` and write back, all under the planning lock. If `change` raises,
    nothing is written."""
    return json_file.update(
        file_path(state_dir),
        state_dir / ".planning.mutex",
        cast(Callable[[dict[str, Any]], _T], change),
        defaults=defaults,
        error_code="planning_corrupted",
        shapes=_SHAPES,
        writer=lambda _p, data: _write(state_dir, cast(PlanningDocument, data)),
    )
