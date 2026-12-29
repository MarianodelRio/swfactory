"""Store I/O for `<state_dir>/quick.json`."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast

from swfactory.domain.records import QuickDocument
from swfactory.store import json_file

_T = TypeVar("_T")
SCHEMA_VERSION = 1
_SHAPES: dict[str, type] = {"entries": list, "next_id": int}


def file_path(state_dir: Path) -> Path:
    return state_dir / "quick.json"


def defaults() -> QuickDocument:
    return {"schema_version": SCHEMA_VERSION, "next_id": 1, "entries": []}


def read(state_dir: Path) -> QuickDocument:
    """The whole quick-changes document with defaults filled in; a missing file is an empty document."""
    return cast(
        QuickDocument,
        json_file.read(
            file_path(state_dir),
            defaults=defaults,
            error_code="quick_corrupted",
            shapes=_SHAPES,
        ),
    )


def _write(state_dir: Path, data: QuickDocument) -> None:
    json_file.write(file_path(state_dir), data)


def update(state_dir: Path, change: Callable[[QuickDocument], _T]) -> _T:
    """Read, apply `change` and write back, all under the quick lock. If `change` raises,
    nothing is written."""
    return json_file.update(
        file_path(state_dir),
        state_dir / ".quick.mutex",
        cast(Callable[[dict[str, Any]], _T], change),
        defaults=defaults,
        error_code="quick_corrupted",
        shapes=_SHAPES,
        writer=lambda _p, data: _write(state_dir, cast(QuickDocument, data)),
    )
