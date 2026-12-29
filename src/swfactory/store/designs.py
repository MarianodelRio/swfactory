"""The only reader of a change's files under `.factory/changes/`: folders, `design.md`, approval,
rejection and the approved task ids."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import design_model


@dataclass(frozen=True)
class ChangeMeta:
    """What a change folder says now. `text` and `digest` are None without a `design.md`."""

    text: str | None
    digest: str | None
    approval: dict[str, Any] | None
    rejected: bool
    rejection: dict[str, Any] | None  # None too when `rejection.json` cannot be read
    is_current: bool  # approved for the design it has now


def read_change_meta(folder: Path) -> ChangeMeta:
    path = folder / "design.md"
    text = design_model.normalize(read_design(path)) if path.exists() else None
    digest = design_model.digest(text) if text is not None else None
    approval = approval_of(folder)
    rejected = (folder / "rejection.json").exists()
    rejection = None
    if rejected:
        try:
            data = read_json(folder / "rejection.json")
            rejection = data if isinstance(data, dict) else None
        except (OSError, ValueError):
            pass
    current = digest is not None and approval is not None and approval.get("design_digest") == digest
    return ChangeMeta(text, digest, approval, rejected, rejection, current)


def read_design(path: Path) -> str:
    """Read a design file as UTF-8, turning encoding errors into a structured FactoryError naming the file."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeError as exc:
        raise FactoryError("design_invalid", f"{path} is not valid UTF-8: {exc}", EXIT_PRECONDITION) from exc


def change_folders(changes_dir: Path) -> list[tuple[str, Path]]:
    """(change id, folder) of every change, in number order."""
    found = []
    if changes_dir.is_dir():
        for entry in changes_dir.iterdir():
            match = design_model.CHANGE_FOLDER.match(entry.name)
            if match and entry.is_dir():
                found.append((int(match.group(2)), match.group(1), entry))
    return [(change_id, folder) for _, change_id, folder in sorted(found, key=lambda f: (f[0], f[1]))]


def change_folder(changes_dir: Path, change_id: str) -> Path | None:
    """The folder of `change_id` (with or without its slug), or None."""
    return next((folder for found, folder in change_folders(changes_dir) if found == change_id), None)


def approval_of(folder: Path) -> dict[str, Any] | None:
    return read_json(folder / "approval.json")


def approved_task_ids(folder: Path) -> list[str]:
    """Task ids of the change's `tasks.yaml` (the last approved task list)."""
    path = folder / "tasks.yaml"
    if not path.exists():
        return []
    data = design_model.load_yaml(path.read_text(encoding="utf-8")) or {}
    return [str(t["id"]) for t in data.get("tasks", []) if isinstance(t, dict) and "id" in t]


def known_tasks(changes_dir: Path, exclude: str) -> set[str]:
    """Ids of approved tasks of other changes (their `tasks.yaml`)."""
    return {task_id for change_id, folder in change_folders(changes_dir) if change_id != exclude
            for task_id in approved_task_ids(folder)}


def read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data
