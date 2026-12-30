"""Shared locked, secret-masked, atomic JSON state file I/O."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

from swfactory.core import system
from swfactory.core.output import EXIT_ERROR, FactoryError, redact_secrets

_T = TypeVar("_T")


def read(
    path: Path,
    *,
    defaults: Callable[[], Mapping[str, Any]],
    error_code: str,
    shapes: Mapping[str, type] | None = None,
) -> dict[str, Any]:
    """Read a JSON object file with defaults filled in; a missing file returns `defaults()`."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return dict(defaults())
    except (OSError, ValueError) as exc:
        raise FactoryError(error_code, f"{path} is unreadable: {exc}", EXIT_ERROR) from exc
    if not isinstance(loaded, dict):
        raise FactoryError(error_code, f"{path} is not a JSON object", EXIT_ERROR)
    data: dict[str, Any] = {**defaults(), **loaded}
    if shapes:
        for key, kind in shapes.items():
            if not isinstance(data[key], kind):
                raise FactoryError(error_code, f"{path}: '{key}' has the wrong type", EXIT_ERROR)
    return data


def write(path: Path, data: Mapping[str, Any]) -> None:
    """Write `data` as masked, indented JSON atomically."""
    system.write_atomic(path, redact_secrets(json.dumps(data, indent=2, ensure_ascii=False)) + "\n")


def update(
    path: Path,
    mutex_path: Path,
    change: Callable[[dict[str, Any]], _T],
    *,
    defaults: Callable[[], Mapping[str, Any]],
    error_code: str,
    shapes: Mapping[str, type] | None = None,
    writer: Callable[[Path, dict[str, Any]], None] | None = None,
) -> _T:
    """Read, apply `change` and write back, all under `mutex_path`. If `change` raises, nothing is written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with system.exclusive_lock(mutex_path):
        data = read(path, defaults=defaults, error_code=error_code, shapes=shapes)
        result = change(data)
        (writer or write)(path, data)
        return result
