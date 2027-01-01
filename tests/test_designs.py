"""Tests for swfactory.store.designs, the reader of a change's design files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from swfactory.core.output import FactoryError
from swfactory.domain import design_model
from swfactory.store import designs


def _change(changes: Path, name: str) -> Path:
    folder = changes / name
    folder.mkdir(parents=True)
    return folder


def test_change_folders_are_in_number_order(tmp_path: Path) -> None:
    changes = tmp_path / "changes"
    for name in ("CHG-10-later", "CHG-2-early", "CHG-1-first"):
        _change(changes, name)
    (changes / "not-a-change").mkdir()
    (changes / "CHG-3-a-file").write_text("x", encoding="utf-8")

    found = designs.change_folders(changes)

    assert [change_id for change_id, _ in found] == ["CHG-1", "CHG-2", "CHG-10"]
    assert designs.change_folder(changes, "CHG-2") == changes / "CHG-2-early"
    assert designs.change_folder(changes, "CHG-9999") is None


def test_change_folders_of_missing_directory(tmp_path: Path) -> None:
    assert designs.change_folders(tmp_path / "missing") == []
    assert designs.change_folder(tmp_path / "missing", "CHG-1") is None


def test_read_change_meta_without_design(tmp_path: Path) -> None:
    meta = designs.read_change_meta(tmp_path)

    assert meta.text is None
    assert meta.digest is None
    assert meta.approval is None
    assert meta.rejected is False
    assert meta.rejection is None
    assert meta.is_current is False


def test_read_change_meta_current_approval(tmp_path: Path) -> None:
    text = "# Design\n\nBody.\n"
    (tmp_path / "design.md").write_text(text, encoding="utf-8")
    digest = design_model.digest(design_model.normalize(text))
    approval = {"design_digest": digest, "approved_by": "owner"}
    (tmp_path / "approval.json").write_text(json.dumps(approval), encoding="utf-8")

    meta = designs.read_change_meta(tmp_path)

    assert meta.digest == digest
    assert meta.approval == approval
    assert meta.is_current is True


def test_read_change_meta_stale_approval(tmp_path: Path) -> None:
    (tmp_path / "design.md").write_text("# Design\n", encoding="utf-8")
    (tmp_path / "approval.json").write_text(
        json.dumps({"design_digest": "stale"}), encoding="utf-8"
    )

    assert designs.read_change_meta(tmp_path).is_current is False


def test_read_change_meta_rejection(tmp_path: Path) -> None:
    (tmp_path / "rejection.json").write_text(
        json.dumps({"reason": "needs work"}), encoding="utf-8"
    )

    meta = designs.read_change_meta(tmp_path)

    assert meta.rejected is True
    assert meta.rejection == {"reason": "needs work"}


def test_read_change_meta_unreadable_rejection(tmp_path: Path) -> None:
    (tmp_path / "rejection.json").write_text("not json", encoding="utf-8")

    meta = designs.read_change_meta(tmp_path)

    assert meta.rejected is True
    assert meta.rejection is None


def test_read_design_rejects_invalid_utf8(tmp_path: Path) -> None:
    path = tmp_path / "design.md"
    path.write_bytes(b"\xff\xfe invalid")

    with pytest.raises(FactoryError) as excinfo:
        designs.read_design(path)

    assert "not valid UTF-8" in str(excinfo.value)


def test_approved_task_ids(tmp_path: Path) -> None:
    assert designs.approved_task_ids(tmp_path) == []

    (tmp_path / "tasks.yaml").write_text(
        "tasks:\n  - id: T-1\n  - id: 2\n  - title: no id\n", encoding="utf-8"
    )

    assert designs.approved_task_ids(tmp_path) == ["T-1", "2"]


def test_known_tasks_excludes_own_change(tmp_path: Path) -> None:
    changes = tmp_path / "changes"
    own = _change(changes, "CHG-1-own")
    other = _change(changes, "CHG-2-other")
    (own / "tasks.yaml").write_text("tasks:\n  - id: T-own\n", encoding="utf-8")
    (other / "tasks.yaml").write_text("tasks:\n  - id: T-other\n", encoding="utf-8")

    assert designs.known_tasks(changes, exclude="CHG-1") == {"T-other"}


def test_read_json_missing_file(tmp_path: Path) -> None:
    assert designs.read_json(tmp_path / "missing.json") is None
    assert designs.approval_of(tmp_path) is None
