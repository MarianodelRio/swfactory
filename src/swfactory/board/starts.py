"""In-memory start markers for the board: tracks tasks currently starting and recent failures."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_CONFLICT, FactoryError, mask_secrets
from swfactory.store import config
from swfactory.store.state import now

# The starts the board is running (in memory, so every tab and a reload see them) and the last one that
# failed, per task, until Start is pressed again or the person dismisses it.
_starts: dict[tuple[str, str], dict[str, Any]] = {}
_starts_lock = threading.Lock()


def prune(state_dir: Path, task_ids: Any, done_ids: Any = ()) -> None:
    """Forget start markers for tasks that left the catalog or are done (unless actively starting)."""
    root = str(state_dir)
    done = set(done_ids)
    with _starts_lock:
        for key in [k for k, v in _starts.items()
                    if k[0] == root and (k[1] not in task_ids or (k[1] in done and not v.get("since")))]:
            _starts.pop(key, None)


def begin_start(state_dir: Path, task_id: str, agent: str | None, ctx: Context) -> str:
    """Record that a Start of this task is running, or refuse a second one. Returns the task id."""
    key = (str(state_dir), task_id)
    with _starts_lock:
        if (_starts.get(key) or {}).get("since"):
            raise FactoryError("start_running", f"{task_id} is already starting", EXIT_CONFLICT)
        _starts[key] = {"since": now(), "agent": agent or config.load_config(
            ctx.main_checkout / ".factory" / "config.toml")["agents"]["lead"] or None}
    return task_id


def end_start(state_dir: Path, task_id: str, error: FactoryError | None = None) -> None:
    """The start ended: forget it, and keep why it failed. A refusal that is not a failed start (the
    task is claimed, not ready or unknown) is not kept."""
    with _starts_lock:
        key = (str(state_dir), task_id)
        if error is None or error.code in ("task_claimed", "task_not_ready", "task_not_found"):
            _starts.pop(key, None)
        else:
            _starts[key] = {"failed": {"reason": mask_secrets(error.message), "at": now()}}


def dismiss_start(state_dir: Path, task_id: str) -> None:
    """Clear a recorded start failure for a task."""
    with _starts_lock:
        if "failed" in (_starts.get((str(state_dir), task_id)) or {}):
            del _starts[(str(state_dir), task_id)]


def starting_ids(state_dir: Path) -> set[str]:
    """The tasks a Start is running for."""
    with _starts_lock:
        return {task for (root, task), found in _starts.items() if root == str(state_dir) and found.get("since")}


def mark_start(row: dict[str, Any], state_dir: Path) -> None:
    """`starting` (since when) while a Start runs, `start_failed` (reason, at) after one failed."""
    with _starts_lock:
        found = _starts.get((str(state_dir), row["id"]))
    row["starting"], row["start_failed"] = None, None
    if not found:
        return
    if found.get("since"):
        row["starting"] = {"since": found["since"]}
        row["agent"] = row.get("agent") or found.get("agent")
    elif row["state"] in ("pending", "ready") or (row["state"] == "in_progress" and row["liveness"] != "alive"):
        row["start_failed"] = found["failed"]
