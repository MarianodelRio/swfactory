"""Short local record of quick changes (`/factory-quick`), kept in `<state_dir>/quick.json`.

Every write is atomic (temp file + replace), happens under an exclusive lock with the whole
read-modify-write inside it, and goes through `mask_secrets`. Unknown keys are kept on rewrite.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Literal, Protocol, TypeVar, cast

from swfactory.adapters import git
from swfactory.core import system
from swfactory.core.output import EXIT_ERROR, FactoryError, mask_secrets
from swfactory.domain.records import QuickDocument, QuickEntry
from swfactory.store.state import TaskStore, now

_T = TypeVar("_T")
SCHEMA_VERSION = 1


class _Context(Protocol):
    main_checkout: Path
    store: TaskStore

    def base(self) -> str | None: ...


def _file(state_dir: Path) -> Path:
    return state_dir / "quick.json"


def _defaults() -> QuickDocument:
    return {"schema_version": SCHEMA_VERSION, "next_id": 1, "entries": []}


def read(state_dir: Path) -> QuickDocument:
    """The whole quick-changes document with defaults filled in; a missing file is an empty document."""
    path = _file(state_dir)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _defaults()
    except (OSError, ValueError) as exc:
        raise FactoryError("quick_corrupted", f"{path} is unreadable: {exc}", EXIT_ERROR) from exc
    if not isinstance(loaded, dict):
        raise FactoryError("quick_corrupted", f"{path} is not a JSON object", EXIT_ERROR)
    data = {**_defaults(), **loaded}
    shapes: dict[str, type] = {"entries": list, "next_id": int}
    for key, kind in shapes.items():
        if not isinstance(data[key], kind):
            raise FactoryError("quick_corrupted", f"{path}: '{key}' has the wrong type", EXIT_ERROR)
    return cast(QuickDocument, data)


def _write(state_dir: Path, data: QuickDocument) -> None:
    system.write_atomic(_file(state_dir), mask_secrets(json.dumps(data, indent=2, ensure_ascii=False)) + "\n")


def update(state_dir: Path, change: Callable[[QuickDocument], _T]) -> _T:
    """Read, apply `change` and write back, all under the quick lock. If `change` raises,
    nothing is written."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with system.exclusive_lock(state_dir / ".quick.mutex"):
        data = read(state_dir)
        result = change(data)
        _write(state_dir, data)
        return result


def _outcome(entry: QuickEntry, ctx: _Context) -> tuple[Literal["merged", "dropped"], str] | None:
    """(`merged` or `dropped`, when) for a published change, or None while it waits."""
    commit, base = entry.get("commit"), ctx.base()
    if commit and base:
        targets = (f"origin/{base}",) if git.has_remote("origin", ctx.main_checkout) else (base,)
        for ref in targets:
            if git.ref_exists(ref, ctx.main_checkout) and git.is_ancestor(str(commit), ref, ctx.main_checkout):
                return "merged", git.merged_at(str(commit), ref, ctx.main_checkout) or now()
    pull_request = entry.get("pull_request")
    if not isinstance(pull_request, dict) or not pull_request.get("number"):
        return None
    found = git.pr_state(int(pull_request["number"]), ctx.main_checkout)
    if found.get("state") == "MERGED":
        return "merged", str(found.get("mergedAt") or now())
    return ("dropped", now()) if found.get("state") == "CLOSED" else None


def record_merges(ctx: _Context) -> list[str]:
    """Move `published` quick changes to `merged` (or `dropped` if their PR was closed).
    Never asks `gh` for entries that are already `merged` or `dropped`, and never raises."""
    try:
        data = read(ctx.store.root)
    except FactoryError as exc:
        return [exc.message]
    published = [e for e in data["entries"] if isinstance(e, dict) and e.get("state") == "published"]
    if not published:
        return []

    updates: dict[str, tuple[Literal["merged", "dropped"], str]] = {}
    for entry in published:
        try:
            if found := _outcome(entry, ctx):
                updates[str(entry.get("id"))] = found
        except FactoryError:
            continue  # no `gh`, no network: asked again the next time
    if not updates:
        return []

    def apply(doc: QuickDocument) -> None:
        for entry in doc["entries"]:
            if not isinstance(entry, dict):
                continue
            qid = entry.get("id")
            if qid in updates and entry.get("state") == "published":
                new_state, when = updates[qid]
                entry["state"], entry["finished_at"] = new_state, when

    try:
        update(ctx.store.root, apply)
    except FactoryError as exc:
        return [exc.message]
    return []
