"""Explicit task/session membership and read-only provider metadata discovery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from swfactory import config
from swfactory.adapters import agents as agent_providers
from swfactory.output import EXIT_CONFLICT, EXIT_PRECONDITION, FactoryError
from swfactory.state import TaskStore, now

ROLES = ("lead", "review", "validation", "subagent")


def attach(task_id: str, provider: str, session_id: str, role: str, parent: str | None,
           store: TaskStore) -> dict[str, Any]:
    if provider not in config.AGENT_NAMES or role not in ROLES:
        raise FactoryError("session_invalid", "unsupported provider or session role", EXIT_PRECONDITION)
    if store.read_task(task_id) is None:
        raise FactoryError("task_not_started", f"{task_id} has no recorded state", EXIT_PRECONDITION)
    if any(not sid.strip() or any(c in sid for c in ("/", "\\", "\n", "\r"))
           for sid in (session_id, parent) if sid is not None):
        raise FactoryError("session_invalid", "use the provider session id, not a file path", EXIT_PRECONDITION)
    if parent == session_id:
        raise FactoryError("session_invalid", "a session cannot be its own parent", EXIT_PRECONDITION)
    item = {"provider": provider, "id": session_id, "role": role, "parent": parent}

    def apply(state: dict[str, Any]) -> dict[str, Any]:
        registered = state.setdefault("sessions", [])
        previous = next((s for s in registered if s["provider"] == provider and s["id"] == session_id), None)
        if previous and any(previous[k] != item[k] for k in item):
            raise FactoryError("session_conflict", "this session is already attached with different metadata",
                               EXIT_CONFLICT)
        if not previous:
            ancestry = {s["id"]: s.get("parent") for s in registered if s["provider"] == provider}
            ancestor = parent
            visited = {session_id}
            while ancestor:
                if ancestor in visited:
                    raise FactoryError("session_invalid", "session ancestry would contain a cycle", EXIT_PRECONDITION)
                visited.add(ancestor)
                ancestor = ancestry.get(ancestor)
            registered.append({**item, "attached_at": now()})
        attempts = state.get("attempts")
        if role == "lead" and attempts and attempts[-1].get("agent") is None:  # started by hand, not by launch
            attempts[-1]["agent"] = provider
        return state

    state = store.update_task(task_id, apply, "session_attached")
    return {"task": task_id, "sessions": state["sessions"]}


def session_files(provider: str, home: Path, workspace: Path, registered: list[dict[str, Any]],
                  gaps: list[str], *, folders: list[Path] | None = None,
                  index: list[dict[str, Any]] | None = None) -> tuple[list[Path], list[Path]]:
    """Root and child session files for `provider` in `workspace`."""
    return agent_providers.get(provider).session_files(home, workspace, registered, gaps,
                                                       folders=folders, index=index)
