"""Who did it: the History step's `who` from an event's `by`, and the board log's line per action."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

from swfactory.core.output import mask_secrets
from swfactory.store.state import now

# The only keys of an action's body that are logged: ids and switches, never what a person wrote.
LOGGED_KEYS = ("task", "change", "run", "idea", "agent", "lead", "reviewer", "category", "group", "preview",
               "replace", "relaunch", "remove", "confirm", "keep", "fresh",
               "mode", "paused", "max_running", "quota_threshold", "git_cleanup")
VALUE_LIMIT = 80
LOG_MAX_BYTES = 1024 * 1024


def rotate_log(log: Path, max_bytes: int | None = None) -> None:
    """Keep `log` bounded by rotating `log -> log.1` once it reaches `max_bytes`."""
    limit = LOG_MAX_BYTES if max_bytes is None else max_bytes
    with contextlib.suppress(OSError):
        if log.stat().st_size >= limit:
            os.replace(log, log.with_name(f"{log.name}.1"))


def attribute(step: dict[str, Any], by: Any, provider: str | None) -> None:
    """Add `via` to a step and correct its `who`; a line without `by` (older) keeps the guess."""
    via = by.get("via") if isinstance(by, dict) else None
    if not isinstance(via, str):
        return
    step["via"] = via
    if via in ("cli", "board"):
        step["who"] = {"role": "person", "provider": None}
    elif via == "pilot" and step["who"]["role"] == "person":
        step["who"] = {"role": "pilot", "provider": None}
    elif via == "agent" and step["who"]["role"] == "person":
        step["who"] = {"role": "lead", "provider": provider}


def _value(value: Any) -> str:
    """One masked word: masked before the cut (a cut secret would not match), no spaces or line breaks."""
    text = value if isinstance(value, str) else json.dumps(value)
    return "".join(c if c.isprintable() and not c.isspace() else "_" for c in mask_secrets(text))[:VALUE_LIMIT]


def log_action(log: Path, path: str, body: dict[str, Any], status: int, code: str | None) -> None:
    """Append the line of one board action; a log that cannot be written never fails the action."""
    rotate_log(log)
    words = [now(), "action", "POST", path, *(f"{k}={_value(body[k])}" for k in LOGGED_KEYS if k in body),
             f"status={status}", f"code={code}" if code else ("ok" if status < 400 else "failed")]
    with contextlib.suppress(OSError), log.open("a", encoding="utf-8", newline="\n") as file:
        file.write(mask_secrets(" ".join(words)) + "\n")
