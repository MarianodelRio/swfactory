"""Reading the JSONL files agents keep their sessions in."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def read_jsonl(path: Path, size: int | None = None, tail: bool = False) -> tuple[list[dict[str, Any]], bool]:
    """The JSON objects in the last (or first) `size` bytes (or the whole file when `size` is None),
    and whether the file was longer than `size`. A line cut in half is dropped; malformed lines are
    skipped. Raises OSError on read error."""
    with path.open("rb") as handle:
        length = handle.seek(0, os.SEEK_END)
        if size is None:
            handle.seek(0)
            data = handle.read()
            cut = False
        else:
            handle.seek(max(0, length - size) if tail else 0)
            data = handle.read(size)
            cut = length > size
    lines = data.split(b"\n")
    if tail and cut:
        lines = lines[1:]
    found = []
    for line in lines:
        try:
            entry = json.loads(line.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict):
            found.append(entry)
    return found, cut
