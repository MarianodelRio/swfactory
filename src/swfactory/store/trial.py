"""The last `init --trial` in `<state>/init-trial.json`: the only module that writes it.

It keeps a digest of what was tried and how each part ended, never a command's output; every
string goes through `mask_secrets`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from swfactory.core import system
from swfactory.core.output import mask_secrets

SCHEMA_VERSION = 1


def _path(state_dir: Path) -> Path:
    return state_dir / "init-trial.json"


def write(state_dir: Path, digest: str, setup: str, ready: str | None, checks: dict[str, str]) -> None:
    record = {"schema_version": SCHEMA_VERSION, "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "digest": digest, "setup": setup, "ready": ready,
              "checks": [{"name": name, "status": status} for name, status in checks.items()]}
    system.write_atomic(_path(state_dir), mask_secrets(json.dumps(record, indent=2, ensure_ascii=False)) + "\n")


def read(state_dir: Path) -> dict[str, Any] | None:
    """The record, or None if there is none or it cannot be read."""
    try:
        data = json.loads(_path(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION
            or not isinstance(data.get("digest"), str) or not isinstance(data.get("checks"), list)
            or not all(isinstance(c, dict) and "name" in c and "status" in c for c in data["checks"])):
        return None
    return data
