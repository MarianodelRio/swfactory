"""Pilot state (`pilot.json`), bounded decision log (`pilot-log.jsonl`), and engine OS lock.

Every write goes through `mask_secrets` and uses atomic replacement under a file mutex.
Raises FactoryError `pilot_state_invalid` when an existing `pilot.json` cannot be modified safely.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from swfactory.core import clock, system
from swfactory.core.output import EXIT_ERROR, FactoryError, mask_secrets
from swfactory.domain.pilot import MODES, automatic
from swfactory.store import config

SCHEMA_VERSION = 1
DEFAULT_QUOTA_THRESHOLD = 90
LOG_MAX_LINES = 1000
LOG_KEEP_LINES = 500
ENGINE_STALE_SECONDS = 120.0
LINE_MAX_CHARS = 160

STATE_FILE = "pilot.json"
LOG_FILE = "pilot-log.jsonl"
MUTEX_FILE = ".pilot.mutex"
LOG_MUTEX_FILE = ".pilot-log.mutex"
LOCK_FILE = "pilot.lock"
HOLDER_FILE = "pilot.holder"
_TAIL_CHUNK = 65536


def defaults() -> dict[str, Any]:
    """Fresh default Pilot state (Copilot mode)."""
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "copilot",
        "paused": False,
        "max_running": None,
        "quota_threshold": DEFAULT_QUOTA_THRESHOLD,
        "lead": None,
        "reviewer": None,
        "changed_at": None,
        "changed_by": None,
        "revision": 0,  # counts mode changes, pauses and continues: an older action writes no tries or holds
        "tries": {},
        "held": {},
        "merge_requests": {},  # task id -> {at, by, commit}: finished work the person asked to merge
    }


def state_path(state_dir: Path) -> Path:
    return state_dir / STATE_FILE


def log_path(state_dir: Path) -> Path:
    return state_dir / LOG_FILE


def _lock_path(state_dir: Path) -> Path:
    return state_dir / "locks" / LOCK_FILE


def _holder_path(state_dir: Path) -> Path:
    return state_dir / "locks" / HOLDER_FILE


def _normalize(loaded: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    version = loaded.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        return defaults(), f"pilot.json has unsupported schema_version {version!r}; using copilot"
    mode = loaded.get("mode", "copilot")
    if mode not in MODES:
        return defaults(), f"pilot.json has invalid mode {mode!r}; using copilot"
    state = {**defaults(), **loaded}
    state["paused"] = bool(state.get("paused", False))
    max_running = state.get("max_running")
    if max_running is not None and (type(max_running) is not int or not 1 <= max_running <= 10):
        state["max_running"] = None
    quota = state.get("quota_threshold", DEFAULT_QUOTA_THRESHOLD)
    if type(quota) is not int or not 1 <= quota <= 100:
        state["quota_threshold"] = DEFAULT_QUOTA_THRESHOLD
    for key in ("lead", "reviewer"):
        if state.get(key) not in config.AGENT_NAMES:
            state[key] = None
    if type(state.get("revision")) is not int:
        state["revision"] = 0
    if not isinstance(state.get("tries"), dict):
        state["tries"] = {}
    if not isinstance(state.get("held"), dict):
        state["held"] = {}
    if not isinstance(state.get("merge_requests"), dict):
        state["merge_requests"] = {}
    return state, None


def load(state_dir: Path) -> tuple[dict[str, Any], str | None]:
    """Read `pilot.json`; missing file returns defaults. Unknown version or corrupt file falls back to Copilot
    with a warning so the engine never acts on unreadable state."""
    path = state_path(state_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return defaults(), None
    except (OSError, ValueError) as exc:
        return defaults(), f"pilot.json is unreadable ({mask_secrets(str(exc))}); using copilot"
    if not isinstance(raw, dict):
        return defaults(), "pilot.json is not a JSON object; using copilot"
    return _normalize(raw)


def read(state_dir: Path) -> dict[str, Any]:
    """Current Pilot state (defaults on missing or unreadable file)."""
    return load(state_dir)[0]


def has_work(state: dict[str, Any]) -> bool:
    """Whether the engine has something to do: Autopilot not paused, or merges the person asked for."""
    return automatic(state) or bool(state["merge_requests"])


def _current(path: Path) -> dict[str, Any]:
    """The state `update` starts from; a file it cannot read safely is `pilot_state_invalid`."""
    fix = "swfactory pilot mode copilot"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FactoryError("pilot_state_invalid", f"{path} is unreadable: {exc}", EXIT_ERROR, next=fix) from exc
    if not isinstance(raw, dict):
        raise FactoryError("pilot_state_invalid", f"{path} is not a JSON object", EXIT_ERROR, next=fix)
    current, warning = _normalize(raw)
    if warning:
        raise FactoryError("pilot_state_invalid", warning, EXIT_ERROR, next=fix)
    return current


def update(state_dir: Path, fn: Callable[[dict[str, Any]], dict[str, Any]], *,
           recover: bool = False) -> dict[str, Any]:
    """Atomically read-modify-write `pilot.json` under an exclusive lock. With `recover`, a file that cannot
    be used is copied to `pilot.json.bak` and replaced."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_path(state_dir)
    with system.exclusive_lock(state_dir / MUTEX_FILE):
        current = defaults()
        if path.exists():
            try:
                current = _current(path)
            except FactoryError:
                if not recover:
                    raise
                old = path.read_text(encoding="utf-8", errors="replace")
                system.write_atomic(path.with_name(path.name + ".bak"), mask_secrets(old))
        updated = fn(copy.deepcopy(current))
        updated["schema_version"] = SCHEMA_VERSION
        payload = mask_secrets(json.dumps(updated, indent=2, ensure_ascii=False)) + "\n"
        system.write_atomic(path, payload)
        return updated


def set_agents(state_dir: Path, lead: str | None, reviewer: str | None) -> dict[str, Any]:
    """Save the agents chosen on this computer; None means the repository's `[agents]`."""
    return update(state_dir, lambda state: {**state, "lead": lead, "reviewer": reviewer})


def clean_line(value: Any, limit: int = LINE_MAX_CHARS) -> str | None:
    if value is None:
        return None
    line = " ".join(mask_secrets(str(value)).split())
    if len(line) <= limit:
        return line
    return line[: limit - 1].rstrip() + "…"


def _read_tail_bytes_lines(path: Path, max_lines: int) -> tuple[list[bytes], bool]:
    """Read up to `max_lines` newline-terminated lines from the tail of `path`."""
    collected: list[bytes] = []
    with path.open("rb") as handle:
        end = handle.seek(0, os.SEEK_END)
        tail = b""
        while end > 0 and len(collected) < max_lines:
            chunk_size = min(_TAIL_CHUNK, end)
            start = end - chunk_size
            handle.seek(start)
            buf = handle.read(chunk_size) + tail
            end = start
            parts = buf.split(b"\n")
            tail, lines = (parts[0], parts[1:]) if start > 0 else (b"", parts)
            non_empty = [line for line in lines if line]
            collected = non_empty + collected
    return collected[-max_lines:], end == 0


def append_log(state_dir: Path, entry: dict[str, Any]) -> None:
    """Append one decision log line, masking secrets and bounding to 1000→500 lines."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = log_path(state_dir)
    sanitized = dict(entry)
    sanitized.setdefault("at", clock.now())
    if "text" in sanitized and sanitized["text"] is not None:
        sanitized["text"] = clean_line(sanitized["text"])
    if "error" in sanitized and sanitized["error"] is not None:
        sanitized["error"] = clean_line(sanitized["error"])
    encoded = mask_secrets(json.dumps(sanitized, ensure_ascii=False))
    with system.exclusive_lock(state_dir / LOG_MUTEX_FILE):
        with path.open("a+b") as handle:
            end = handle.seek(0, os.SEEK_END)
            torn = end > 0 and handle.seek(end - 1) >= 0 and handle.read(1) != b"\n"  # a line cut by a crash
            handle.write((b"\n" if torn else b"") + encoded.encode("utf-8") + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        if path.stat().st_size < LOG_MAX_LINES * 100:  # too short to hold LOG_MAX_LINES lines: skip counting
            return
        lines = [line for line in path.read_text(encoding="utf-8", errors="replace").split("\n") if line]
        if len(lines) >= LOG_MAX_LINES:
            kept = "\n".join(lines[-LOG_KEEP_LINES:]) + "\n"
            system.write_atomic(path, kept)


def read_log(state_dir: Path, limit: int | None = 20) -> list[dict[str, Any]]:
    """Read decision log entries (last `limit` from the tail, or all if `limit is None`)."""
    if limit is not None and limit <= 0:
        return []
    path = log_path(state_dir)
    try:
        raw_lines = path.read_bytes().splitlines() if limit is None else _read_tail_bytes_lines(path, 2 * limit)[0]
    except OSError:
        return []
    entries: list[dict[str, Any]] = []
    for raw in raw_lines:
        try:
            item = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(item, dict):
            entries.append(item)
    return entries if limit is None else entries[-limit:]


@contextlib.contextmanager
def engine_lock(state_dir: Path) -> Iterator[bool]:
    """Acquire the exclusive OS lock for the Pilot engine without waiting."""
    with system.try_lock(_lock_path(state_dir)) as held:
        yield held


def write_holder(state_dir: Path, *, started_at: str, last_tick_at: str, error: str | None = None) -> None:
    """Record the running Pilot engine holder metadata atomically."""
    path = _holder_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    data = {
        "pid": pid,
        "process_start": system.process_start(pid),
        "started_at": started_at,
        "last_tick_at": last_tick_at,
        "error": clean_line(error) if error is not None else None,
    }
    system.write_atomic(path, mask_secrets(json.dumps(data, indent=2, ensure_ascii=False)) + "\n")


def clear_holder(state_dir: Path) -> None:
    """Remove the Pilot engine holder file on clean shutdown."""
    with contextlib.suppress(OSError):
        _holder_path(state_dir).unlink(missing_ok=True)


def engine_status(state_dir: Path, *, now_at: str | None = None) -> dict[str, Any]:
    """Read-only engine liveness check: pid alive and last_tick_at younger than 2 minutes."""
    path = _holder_path(state_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        return {"running": False, "alive": False, "pid": None, "last_tick_at": None, "error": None}
    pid = data.get("pid")
    last_tick_at = data.get("last_tick_at")
    error = data.get("error")
    pid_alive = isinstance(pid, int) and (cur_start := system.process_start(pid)) is not None and (
        data.get("process_start") is None or cur_start == data.get("process_start")
    )
    tick_dt = clock.parse_time(last_tick_at)
    now_dt = clock.parse_time(now_at or clock.now())
    fresh = tick_dt is not None and now_dt is not None and (now_dt - tick_dt).total_seconds() < ENGINE_STALE_SECONDS
    running = bool(pid_alive and fresh)
    return {
        "running": running,
        "alive": running,
        "pid": pid if running else None,
        "last_tick_at": last_tick_at,
        "error": error,
    }
