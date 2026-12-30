"""Short local record of quick changes (`/factory-quick`), kept in `<state_dir>/quick.json`.

Every write is atomic (temp file + replace), happens under an exclusive lock with the whole
read-modify-write inside it, and goes through `redact_secrets`. Unknown keys are kept on rewrite.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Protocol

from swfactory.adapters import git, github
from swfactory.core.output import FactoryError
from swfactory.domain.records import QuickDocument, QuickEntry
from swfactory.store.quick import SCHEMA_VERSION as SCHEMA_VERSION
from swfactory.store.quick import read as read
from swfactory.store.quick import update as update
from swfactory.store.state import TaskStore, now


class _Context(Protocol):
    main_checkout: Path
    store: TaskStore

    def base(self) -> str | None: ...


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
    found = github.pr_state(int(pull_request["number"]), ctx.main_checkout)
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
