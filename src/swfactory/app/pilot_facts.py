"""One unified path to build Pilot facts for the engine, board, `pilot status`, and `status`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from swfactory.adapters import names
from swfactory.app import (
    limits,
    planning,
    task_cards,
    task_catalog,
    task_context,
    task_views,
)
from swfactory.app import (
    why as app_why,
)
from swfactory.app.task_context import Context
from swfactory.core import clock
from swfactory.domain import pilot as domain_pilot
from swfactory.store import locks, runs
from swfactory.store.state import State

RUNNING_STATES = frozenset({"in_progress", "in_review", "blocked", "interrupted"})


def effective_max(pilot_state: Mapping[str, Any], cfg: Mapping[str, Any]) -> tuple[int, str]:
    """Effective `max_running` and whether it came from local override or `[pilot]` config."""
    override = pilot_state.get("max_running")
    if isinstance(override, int) and 1 <= override <= 10:
        return override, "override"
    return int(cfg["pilot"]["max_running"]), "config"


def _provider_usage_from_snapshot(
    usage_entries: Sequence[Mapping[str, Any]] | None,
    accounts: dict[str, Any],
    task_facts: list[domain_pilot.TaskPilotFact],
    at_dt: datetime,
) -> dict[str, domain_pilot.ProviderUsageFact]:
    blocked_providers: dict[str, str | None] = {}
    for tf in task_facts:
        if tf.why_code == "usage_limit" and not tf.can_resume and tf.limit_provider:
            blocked_providers.setdefault(tf.limit_provider, tf.limit_resets_at)

    usage_map: dict[str, domain_pilot.ProviderUsageFact] = {}
    entries_by_provider = {
        str(e["provider"]): e
        for e in (usage_entries or [])
        if isinstance(e, Mapping) and e.get("provider")
    }
    providers = set(entries_by_provider) | set(accounts) | set(blocked_providers)
    for provider in sorted(providers):
        pct: float | None = None
        resets_at: str | None = None
        entry = entries_by_provider.get(provider)
        if entry is not None:
            windows = [entry[w] for w in limits.WINDOWS if isinstance(entry.get(w), Mapping)]
            if windows:
                best: tuple[float, str | None] | None = None
                for w in windows:
                    r_at = w.get("resets_at")
                    r_dt = clock.parse_time(r_at)
                    val = 0.0 if (r_dt is not None and r_dt <= at_dt) else float(w.get("used_percent") or 0.0)
                    if best is None or (val, r_at or "") > (best[0], best[1] or ""):
                        best = (val, r_at)
                if best is not None:
                    pct, resets_at = best
        elif provider in accounts:
            used = limits.used_percent(accounts, provider)
            if used is not None:
                pct, resets_at = used
        blocked = provider in blocked_providers
        if resets_at is None and blocked:
            resets_at = blocked_providers[provider]
        usage_map[provider] = domain_pilot.ProviderUsageFact(
            provider=provider,
            display_name=names.NAMES.get(provider, provider.capitalize()),
            used_percent=pct,
            resets_at=resets_at,
            blocked_by_limit=blocked,
        )
    return usage_map


def running_task_ids(ctx: Context) -> set[str]:
    """The tasks that hold a place now, read from the state: the Pilot counts again right before it acts."""
    found = set()
    for task_id in task_catalog.catalog(ctx, sync=False):
        record = ctx.store.read_task(task_id)
        if record is not None and record["state"] in RUNNING_STATES:
            found.add(task_id)
    return found


def _task_state(task: Mapping[str, Any], record: State | None, records: Mapping[str, State | None]) -> str:
    if record is not None:
        return str(record["state"])
    if task.get("approved") and all(
        (dep_rec := records.get(dep_id)) is not None and dep_rec.get("state") == "done"
        for dep_id in (task.get("depends_on") or ())
    ):
        return "ready"
    return "pending"


def _lead_alive(
    task_id: str,
    record: State | None,
    row: Mapping[str, Any] | None,
    run_index: dict[tuple[str, str], list[runs.Run]],
) -> bool:
    if row is not None and row.get("liveness") == "alive":
        return True
    mine = run_index.get(("task", task_id), [])
    run_id = record["attempts"][-1].get("run") if record and record.get("attempts") else None
    lead = next((r for r in mine if r["id"] == run_id), None) if run_id else None
    if lead is None:
        leads = [r for r in mine if r["role"] == "lead"]
        lead = leads[-1] if leads else None
    return lead is not None and runs.liveness(lead) == "alive"


UNSET: Any = object()  # `landing` not given (None means: no landing runs)


def collect_facts(
    ctx: Context,
    pilot_state: Mapping[str, Any],
    *,
    rows: Sequence[Mapping[str, Any]] | None = None,
    usage_entries: Sequence[Mapping[str, Any]] | None = None,
    cfg: Mapping[str, Any] | None = None,
    plan: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Mapping[str, Any]] | None = None,
    records: Mapping[str, State | None] | None = None,
    run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
    places: Mapping[str, Mapping[str, Any]] | None = None,
    landing: Mapping[str, Any] | None = UNSET,
    accounts: dict[str, Any] | None = None,
    snapshot_error: str | None = None,
    active_action: tuple[str, str] | None = None,
    at: str | None = None,
) -> domain_pilot.PilotFacts:
    """Build pure `PilotFacts` from pre-collected rows (board/status) or directly from repository state."""
    if snapshot_error is not None:
        return domain_pilot.PilotFacts(
            snapshot_error=str(snapshot_error),
            active_action=active_action,
        )
    cfg = cfg or task_context.task_config(ctx)
    plan = plan if plan is not None else planning.read(ctx.store.root)
    todo_order = {tid: idx for idx, tid in enumerate(plan.get("todo") or []) if isinstance(tid, str)}
    catalog = catalog if catalog is not None else task_catalog.catalog(ctx, sync=False)
    records = records if records is not None else {tid: ctx.store.read_task(tid) for tid in catalog}
    run_index = run_index if run_index is not None else runs.by_subject(ctx.store.root)
    landing_info = locks.landing_holder(ctx.store.root) if landing is UNSET else landing
    accounts = accounts if accounts is not None else ctx.accounts()
    effective_max_val, _ = effective_max(pilot_state, cfg)
    quota_threshold = int(pilot_state.get("quota_threshold") or domain_pilot.DEFAULT_QUOTA_THRESHOLD)
    default_lead = pilot_state.get("lead") or cfg["agents"]["lead"] or None
    default_reviewer = pilot_state.get("reviewer") or cfg["agents"]["reviewer"] or None
    held = pilot_state.get("held") if pilot_state.get("mode") != "copilot" else {}
    now_at = at or clock.now()
    at_dt = clock.parse_time(now_at) or datetime.now(UTC)

    items: list[tuple[str, Mapping[str, Any] | None, State | None, str, bool, Mapping[str, Any] | None]] = []
    if rows is not None:
        for src_row in rows:
            tid = str(src_row["id"])
            items.append((
                tid, catalog.get(tid), records.get(tid), str(src_row["state"]),
                bool(src_row.get("starting")), src_row,
            ))
    else:
        for src_tid, src_task in catalog.items():
            src_rec = records.get(src_tid)
            items.append((src_tid, src_task, src_rec, _task_state(src_task, src_rec, records), False, None))

    task_facts: list[domain_pilot.TaskPilotFact] = []
    running_count = 0
    for tid, task_def, record, state, starting, row in items:
        if state in RUNNING_STATES or starting:
            running_count += 1
        raw_why = row.get("why") if row is not None else None
        if isinstance(raw_why, Mapping):
            why_dict: Mapping[str, Any] = raw_why
        elif task_def is not None:
            if places is None:
                places = locks.verify_places(ctx.store.root)
            why_dict = app_why.explain_task(
                task_def,
                record,
                ctx,
                cfg=dict(cfg),
                at=now_at,
                all_tasks=catalog,
                records=records,
                run_index=run_index,
                planning_doc=plan,
                verify_places=places,
                landing=landing_info,
                accounts=accounts,
                ask_ci=False,
                ask_base=False,
                liveness=row.get("liveness") if row is not None else None,
                broken=row.get("broken_link") if row is not None else None,
                statuses=(row.get("review_status") or {}) if row is not None else None,
                ci=row.get("ci") if row is not None else None,
                scanning=row.get("code_scanning") if row is not None else None,
                pilot_held=held,
            )
        else:
            why_dict = {"code": "unknown", "who": "nobody", "text": "", "next": ""}

        integrate = (
            str(row["integrate"])
            if row is not None and row.get("integrate")
            else (task_views.integrate_mode(dict(task_def), dict(cfg))
                  if task_def is not None else str(cfg["git"]["integrate"]))
        )
        attempt = task_cards.last_attempt(record)
        lead_provider = (
            str(row["agent"])
            if row is not None and row.get("agent")
            else (str(attempt["agent"]) if attempt.get("agent") else None)
        )
        can_resume = (
            bool(row["can_resume"])
            if row is not None and "can_resume" in row
            else (record is not None and limits.can_resume(record, accounts))
        )
        limit_info: Mapping[str, Any] | None = None
        if row is not None and isinstance(row.get("limit"), Mapping):
            limit_info = row.get("limit")
        elif record is not None and isinstance(record.get("limit"), Mapping):
            limit_info = record.get("limit")
        published_at = (
            str(record["published_at"])
            if record is not None and record.get("published_at")
            else (str(row["published_at"]) if row is not None and row.get("published_at") else None)
        )
        ci_fix_used = (
            bool(record.get("ci_fix"))
            if record is not None
            else (bool(row.get("ci_fix")) if row is not None else False)
        )
        in_todo = (bool(row.get("todo")) or tid in todo_order) if row is not None else (tid in todo_order)
        task_facts.append(domain_pilot.TaskPilotFact(
            id=tid,
            state=state,
            why_code=str(why_dict.get("code") or "unknown"),
            why_who=str(why_dict.get("who") or "nobody"),
            why_text=str(why_dict.get("text") or ""),
            why_next=str(why_dict.get("next") or ""),
            why_msg=why_dict.get("msg"),
            in_todo=in_todo,
            todo_index=todo_order.get(tid),
            integrate=integrate,
            lead_provider=lead_provider,
            lead_alive=_lead_alive(tid, record, row, run_index),
            can_resume=can_resume,
            starting=starting,
            published_at=published_at,
            ci_fix_used=ci_fix_used,
            limit_provider=str(limit_info["provider"]) if limit_info and limit_info.get("provider") else None,
            limit_resets_at=str(limit_info["resets_at"]) if limit_info and limit_info.get("resets_at") else None,
        ))

    usage_map = _provider_usage_from_snapshot(usage_entries, accounts, task_facts, at_dt)
    return domain_pilot.PilotFacts(
        tasks=tuple(task_facts),
        running_count=running_count,
        effective_max_running=effective_max_val,
        quota_threshold=quota_threshold,
        ci_fix_mode=str(cfg.get("git", {}).get("ci_fix") or "once"),
        default_lead=str(default_lead) if default_lead else None,
        default_reviewer=str(default_reviewer) if default_reviewer else None,
        usage=usage_map,
        snapshot_error=None,
        active_action=active_action,
        landing_task=str(landing_info["task"]) if landing_info and landing_info.get("task") else None,
    )


def facts_from_snapshot(
    snapshot: Mapping[str, Any],
    ctx: Context,
    pilot_state: Mapping[str, Any],
    *,
    cfg: Mapping[str, Any] | None = None,
    plan: Mapping[str, Any] | None = None,
    active_action: tuple[str, str] | None = None,
    at: str | None = None,
) -> domain_pilot.PilotFacts:
    """Build pure `PilotFacts` from a board snapshot dict and repository state."""
    if snapshot.get("refresh_error"):
        return collect_facts(
            ctx,
            pilot_state,
            snapshot_error=str(snapshot["refresh_error"]),
            active_action=active_action,
            at=at,
        )
    rows = [r for r in (snapshot.get("tasks") or []) if isinstance(r, Mapping)]
    usage_entries = snapshot.get("usage") if isinstance(snapshot.get("usage"), list) else None
    return collect_facts(
        ctx,
        pilot_state,
        rows=rows,
        usage_entries=usage_entries,
        cfg=cfg,
        plan=plan,
        active_action=active_action,
        at=at,
    )
