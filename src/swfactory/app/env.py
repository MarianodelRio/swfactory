"""Application operations for exclusive locks on shared declared environments."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from swfactory.core.output import EXIT_CONFLICT, FactoryError
from swfactory.store import locks


def lock(state_root: Path, environment: str, task_id: str, ttl: int) -> tuple[dict[str, Any], list[str]]:
    if not locks.acquire(state_root, environment, task_id, ttl):
        held = locks.status(state_root, environment) or {}
        message = f"{environment} is locked by {held.get('holder_task_id')} (heartbeat {held.get('heartbeat_at')})"
        raise FactoryError("environment_locked", message, EXIT_CONFLICT,
                           next=f"retry later with growing waits for up to 30 minutes (swfactory env status "
                                f"{environment} says who holds it), then block the task")
    return {"environment": environment, "acquired": True, "lock": locks.status(state_root, environment)}, []


def unlock(state_root: Path, environment: str, task_id: str) -> tuple[dict[str, Any], list[str]]:
    released = locks.release(state_root, environment, task_id)
    warnings = [] if released else [f"{task_id} does not hold {environment}; nothing released"]
    return {"environment": environment, "released": released}, warnings


def heartbeat(state_root: Path, environment: str, task_id: str) -> tuple[dict[str, Any], list[str]]:
    if not locks.heartbeat(state_root, environment, task_id):
        raise FactoryError("not_lock_holder", f"{task_id} does not hold {environment}", EXIT_CONFLICT,
                           next=f"swfactory env lock {environment} --task {task_id}")
    return {"environment": environment, "lock": locks.status(state_root, environment)}, []


def status(state_root: Path, environment: str) -> tuple[dict[str, Any], list[str]]:
    return {"environment": environment, "lock": locks.status(state_root, environment)}, []
