"""The records that explaining tasks and planning the Pilot pass around."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from swfactory.app import task_context
from swfactory.app.design import planning
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task_context import Context
from swfactory.store import locks, runs
from swfactory.store.state import State


@dataclass(frozen=True)
class RepoSnapshot:
    """What one refresh read about the repository, shared by every task it explains."""

    cfg: dict[str, Any]
    catalog: Mapping[str, Mapping[str, Any]]
    records: Mapping[str, State | None]
    run_index: dict[tuple[str, str], list[runs.Run]]
    planning_doc: Mapping[str, Any]
    verify_places: Mapping[str, Mapping[str, Any]]
    landing: Mapping[str, Any] | None  # None: no landing runs
    accounts: dict[str, Any] | None = None  # None: whether a limited task can resume is not told


@dataclass(frozen=True)
class TaskExtras:
    """What a caller already knows about one task; a None field is found out while explaining it."""

    liveness: str | None = None
    broken: bool | None = None
    statuses: Mapping[str, str] | None = None
    ci: Mapping[str, Any] | None = None
    scanning: Mapping[str, Any] | None = None
    merge_wait_error: str | None = None
    merge_wait_checked_at: str | None = None
    start_failed: Mapping[str, Any] | None = None
    starting_since: str | None = None
    pilot_held: Mapping[str, Any] | None = None  # the Pilot's holds by task; `explain_task` reads them when None
    sensitive: list[dict[str, Any]] | None = None
    unpublished: bool | None = None


def read(
    ctx: Context,
    *,
    cfg: dict[str, Any] | None = None,
    catalog: Mapping[str, Mapping[str, Any]] | None = None,
    planning_doc: Mapping[str, Any] | None = None,
) -> RepoSnapshot:
    """A snapshot read now, taking what the caller already has. `accounts` is left out."""
    cfg = cfg or task_context.task_config(ctx)
    catalog = catalog if catalog is not None else task_catalog.catalog(ctx, sync=False)
    return RepoSnapshot(
        cfg=cfg,
        catalog=catalog,
        records={tid: ctx.store.read_task(tid) for tid in catalog},
        run_index=runs.by_subject(ctx.store.root),
        planning_doc=planning_doc if planning_doc is not None else planning.read(ctx.store.root),
        verify_places=locks.verify_places(ctx.store.root),
        landing=locks.landing_holder(ctx.store.root),
    )
