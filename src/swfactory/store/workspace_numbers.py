"""Per-task workspace numbers, port blocks, unique IDs, and resolved `[workspace.env]`.

Only this module writes `.factory/state/workspaces.json`. Every write is atomic under an
exclusive file lock and goes through `mask_secrets`.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import socket
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypedDict, cast

from swfactory.core import system
from swfactory.core.output import EXIT_ERROR, FactoryError, mask_secrets

SCHEMA_VERSION = 1
BLOCK_SIZE = 10
DEFAULT_PORT_BASE = 20000
DEFAULT_PORT_BLOCKS = 1000
ENV_VARS = ("SWFACTORY_WORKSPACE_NUMBER", "SWFACTORY_WORKSPACE_ID", "SWFACTORY_PORT_BASE")
_PLACEHOLDER = re.compile(r"(?<!\$)\{[^{}]*\}")
_IPV6_UNAVAILABLE = frozenset(
    err for err in (
        getattr(errno, "EAFNOSUPPORT", None),
        getattr(errno, "EPROTONOSUPPORT", None),
        getattr(errno, "EADDRNOTAVAIL", None),
    )
    if err is not None
)


class WorkspaceEntry(TypedDict):
    number: int
    port_base: int
    id: str
    path: str


def _file(root: Path) -> Path:
    return root / "workspaces.json"


def _defaults() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "workspaces": {}, "used_ids": []}


def _read(root: Path) -> dict[str, Any]:
    path = _file(root)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _defaults()
    except (OSError, ValueError) as exc:
        raise FactoryError("workspaces_corrupted", f"{path} is unreadable: {exc}", EXIT_ERROR) from exc
    if not isinstance(loaded, dict):
        raise FactoryError("workspaces_corrupted", f"{path} is not a JSON object", EXIT_ERROR)
    data = {**_defaults(), **loaded}
    if not isinstance(data["workspaces"], dict) or not isinstance(data["used_ids"], list):
        raise FactoryError("workspaces_corrupted", f"{path} has an invalid structure", EXIT_ERROR)
    return data


def _write(root: Path, data: dict[str, Any]) -> None:
    system.write_atomic(_file(root), mask_secrets(json.dumps(data, indent=2, ensure_ascii=False)) + "\n")


def _same_folder(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _is_checkout(path: Path) -> bool:
    return path.is_dir() and (path / ".git").exists()


def repo_hash(main: Path | str) -> str:
    """Stable SHA-256 hex digest of `main`, case-normalised for Windows-style paths."""
    raw = str(main)
    if sys.platform == "win32" or "\\" in raw or (len(raw) >= 2 and raw[1] == ":"):
        text = os.path.abspath(raw) if sys.platform == "win32" else raw
        normalized = text.replace("/", "\\")
        if len(normalized) > 3:
            normalized = normalized.rstrip("\\")
        normalized = normalized.lower()
    else:
        normalized = str(Path(raw).resolve())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _candidate_port_base(number: int, repo_offset: int, configured_port_base: int | None) -> int:
    if configured_port_base is not None:
        return configured_port_base + BLOCK_SIZE * (number - 1)
    return DEFAULT_PORT_BASE + BLOCK_SIZE * ((repo_offset + number - 1) % DEFAULT_PORT_BLOCKS)


def _block_free(port_base: int) -> bool:
    """True when all 10 ports in `[port_base, port_base + 10)` can be bound on loopback."""
    if port_base < 1 or port_base + BLOCK_SIZE - 1 > 65535:
        return False
    for port in range(port_base, port_base + BLOCK_SIZE):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", port))
        except OSError:
            return False
        if socket.has_ipv6:
            try:
                with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock6:
                    sock6.bind(("::1", port))
            except OSError as exc:
                if exc.errno not in _IPV6_UNAVAILABLE:
                    return False
    return True


def _make_id(repo_hex: str, raw_name: str, used_ids: set[str]) -> str:
    prefix = f"swf{repo_hex}_"
    max_tail = 32 - len(prefix)
    clean = re.sub(r"[^a-z0-9_]+", "_", raw_name.lower()).strip("_") or "ws"
    if len(clean) > max_tail:
        tail_hash = hashlib.sha256(raw_name.encode("utf-8")).hexdigest()[:6]
        clean = f"{clean[:max_tail - 7].rstrip('_')}_{tail_hash}"
    candidate = f"{prefix}{clean}"
    if candidate not in used_ids:
        return candidate
    suffix_num = 2
    while True:
        suffix = f"_{suffix_num}"
        trimmed = clean[:max_tail - len(suffix)].rstrip("_")
        candidate = f"{prefix}{trimmed}{suffix}"
        if candidate not in used_ids:
            return candidate
        suffix_num += 1


def _prune(data: dict[str, Any], used_ids: set[str]) -> bool:
    changed = False
    for name in list(data["workspaces"]):
        entry = data["workspaces"][name]
        entry_path = entry.get("path") if isinstance(entry, dict) else None
        if entry_path and not _is_checkout(Path(str(entry_path))):
            if entry.get("id"):
                used_ids.add(str(entry["id"]))
            del data["workspaces"][name]
            changed = True
    return changed


def ensure(
    root: Path,
    main: Path,
    path: Path,
    task_id: str | None = None,
    port_base: int | None = None,
    warnings: list[str] | None = None,
    block_free: Callable[[int], bool] = _block_free,
) -> WorkspaceEntry | None:
    """Return the workspace entry for `path`, allocating one if needed. Returns None for `main`."""
    if _same_folder(path, main):
        return None
    root.mkdir(parents=True, exist_ok=True)
    with system.exclusive_lock(root / ".workspaces.mutex"):
        data = _read(root)
        used_ids = {str(item) for item in data.get("used_ids", [])}
        pruned = _prune(data, used_ids)
        name = path.name
        existing = data["workspaces"].get(name)
        if isinstance(existing, dict):
            if existing.get("path") != str(path):
                existing["path"] = str(path)
                pruned = True
            if pruned:
                data["used_ids"] = sorted(used_ids)
                _write(root, data)
            return cast(WorkspaceEntry, existing)

        taken_numbers = {int(e["number"]) for e in data["workspaces"].values() if isinstance(e, dict) and "number" in e}
        digest = repo_hash(main)
        repo_hex = digest[:6]
        repo_offset = int(digest[:8], 16) % DEFAULT_PORT_BLOCKS

        chosen_number: int | None = None
        chosen_port: int | None = None
        first_free_number: int | None = None
        first_free_port: int | None = None
        candidate = 1
        checked = 0
        while checked < DEFAULT_PORT_BLOCKS:
            if candidate not in taken_numbers:
                cand_port = _candidate_port_base(candidate, repo_offset, port_base)
                if first_free_number is None:
                    first_free_number, first_free_port = candidate, cand_port
                if block_free(cand_port):
                    chosen_number, chosen_port = candidate, cand_port
                    break
                checked += 1
            candidate += 1
        if chosen_number is None or chosen_port is None:
            assert first_free_number is not None and first_free_port is not None
            chosen_number, chosen_port = first_free_number, first_free_port
            if warnings is not None:
                warnings.append(f"no free 10-port block found for workspace {name}; assigned port base {chosen_port}")

        ws_id = _make_id(repo_hex, task_id or name, used_ids)
        used_ids.add(ws_id)
        entry: WorkspaceEntry = {
            "number": chosen_number,
            "port_base": chosen_port,
            "id": ws_id,
            "path": str(path),
        }
        data["workspaces"][name] = entry
        data["used_ids"] = sorted(used_ids)
        _write(root, data)
        return entry


def lookup(root: Path, path: Path) -> WorkspaceEntry | None:
    """Read-only lookup for `path` in `.factory/state/workspaces.json`; None if absent or main checkout."""
    if root.name == "state" and root.parent.name == ".factory" and _same_folder(path, root.parent.parent):
        return None
    if not _file(root).exists():
        return None
    data = _read(root)
    entry = data["workspaces"].get(path.name)
    if isinstance(entry, dict) and _is_checkout(path):
        return cast(WorkspaceEntry, entry)
    for item in data["workspaces"].values():
        if isinstance(item, dict) and item.get("path") and _same_folder(Path(str(item["path"])), path):
            return cast(WorkspaceEntry, item) if _is_checkout(path) else None
    return None


def release(root: Path, name: str) -> bool:
    """Release the workspace number for `name`, keeping its ID in `used_ids` so it is never reused."""
    if not _file(root).exists():
        return False
    with system.exclusive_lock(root / ".workspaces.mutex"):
        data = _read(root)
        entry = data["workspaces"].pop(name, None)
        if entry is None:
            return False
        used_ids = {str(item) for item in data.get("used_ids", [])}
        if isinstance(entry, dict) and entry.get("id"):
            used_ids.add(str(entry["id"]))
        data["used_ids"] = sorted(used_ids)
        _write(root, data)
        return True


def env(entry: Mapping[str, Any], workspace_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The `SWFACTORY_*` variables for `entry`, plus resolved `[workspace.env]` entries."""
    number = str(entry["number"])
    ws_id = str(entry["id"])
    port_base = int(entry["port_base"])
    result: dict[str, str] = {
        "SWFACTORY_WORKSPACE_NUMBER": number,
        "SWFACTORY_WORKSPACE_ID": ws_id,
        "SWFACTORY_PORT_BASE": str(port_base),
    }
    if workspace_env:
        replacements = {
            "{number}": number,
            "{id}": ws_id,
            "{port}": str(port_base),
            **{f"{{port+{i}}}": str(port_base + i) for i in range(1, BLOCK_SIZE)},
        }
        for key, value in workspace_env.items():
            result[key] = _PLACEHOLDER.sub(lambda match: replacements.get(match.group(0), match.group(0)), value)
    return result
