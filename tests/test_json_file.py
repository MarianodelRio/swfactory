"""Tests for the shared locked, masked, atomic JSON state file helper."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from swfactory.core.output import EXIT_ERROR, FactoryError
from swfactory.store import json_file


def _defaults() -> dict[str, object]:
    return {"schema_version": 1, "items": [], "count": 0}


def test_missing_file_returns_fresh_defaults(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    first = json_file.read(path, defaults=_defaults, error_code="state_corrupted", shapes={"items": list, "count": int})
    assert first == {"schema_version": 1, "items": [], "count": 0}
    first["items"].append("x")
    second = json_file.read(
        path,
        defaults=_defaults,
        error_code="state_corrupted",
        shapes={"items": list, "count": int},
    )
    assert second["items"] == []


@pytest.mark.parametrize("raw", ["{not json", "[]", json.dumps({"items": "not-a-list"})])
def test_corrupt_file_raises_given_code(tmp_path: Path, raw: str) -> None:
    path = tmp_path / "state.json"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(FactoryError) as caught:
        json_file.read(path, defaults=_defaults, error_code="custom_corrupted", shapes={"items": list, "count": int})
    assert caught.value.code == "custom_corrupted"
    assert caught.value.exit_code == EXIT_ERROR


def test_update_writes_masked_json_atomically(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "state.json"
    mutex = tmp_path / "nested" / ".state.mutex"
    secret = "ghp_" + "a" * 36

    def add_item(data: dict[str, object]) -> int:
        items = data["items"]
        assert isinstance(items, list)
        items.append(f"token {secret}")
        data["count"] = len(items)
        return len(items)

    count = json_file.update(
        path,
        mutex,
        add_item,
        defaults=_defaults,
        error_code="custom_corrupted",
        shapes={"items": list, "count": int},
    )
    assert count == 1
    raw = path.read_text(encoding="utf-8")
    assert secret not in raw
    loaded = json.loads(raw)
    assert loaded["count"] == 1
