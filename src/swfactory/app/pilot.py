"""Pilot application workflows: snapshot facts, actions through existing handlers, CLI operations.

Every task mutation uses `TaskStore(state_dir, {"via": "pilot"})` so History records "by the pilot".
Never imports approval, unblock, recover, cleanup, finish, reply, or mark_merged workflows.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from swfactory.adapters import names
from swfactory.app import (
    limits,
    planning,
    reviewers,
    task_catalog,
    task_claim,
    task_context,
    task_launch,
    task_publish,
    task_resume,
    task_views,
)
from swfactory.app import (
    why as app_why,
)
from swfactory.app.task_context import Context
from swfactory.core import clock
from swfactory.core.languages import say
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError
from swfactory.domain import pilot as domain_pilot
from swfactory.store import locks, runs
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore

ACTIONS = domain_pilot.ACTIONS
PILOT_LEAD_NOTE = "Pilot mode: when finished, do not ask to publish; end your turn."
RUNNING_STATES = frozenset({"in_progress", "in_review", "blocked", "interrupted"})


def _effective_max(pilot_state: Mapping[str, Any], cfg: Mapping[str, Any]) -> tuple[int, str]:
    override = pilot_state.get("max_running")
    if isinstance(override, int) and 1 <= override <= 10:
        return override, "override"
    return int(cfg["pilot"]["max_running"]), "config"


def _provider_usage_from_snapshot(
    usage_entries: list[dict[str, Any]] | None,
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


def facts_from_snapshot(
    snapshot: Mapping[str, Any],
    ctx: Context,
    pilot_state: Mapping[str, Any],
    *,
    cfg: Mapping[str, Any] | None = None,
    plan: Mapping[str, Any] | None = None,
    lock_held: bool = True,
    active_action: tuple[str, str] | None = None,
    at: str | None = None,
) -> domain_pilot.PilotFacts:
    """Build pure `PilotFacts` from a board snapshot dict and repository state."""
    if snapshot.get("refresh_error"):
        return domain_pilot.PilotFacts(
            snapshot_error=str(snapshot["refresh_error"]),
            lock_held=lock_held,
            active_action=active_action,
        )
    cfg = cfg or task_context.task_config(ctx)
    plan = plan if plan is not None else planning.read(ctx.store.root)
    todo_order = {tid: idx for idx, tid in enumerate(plan.get("todo") or []) if isinstance(tid, str)}
    catalog = task_catalog.catalog(ctx, sync=False)
    effective_max, _ = _effective_max(pilot_state, cfg)
    quota_threshold = int(pilot_state.get("quota_threshold") or domain_pilot.DEFAULT_QUOTA_THRESHOLD)
    default_lead = pilot_state.get("lead") or cfg["agents"]["lead"] or None
    default_reviewer = pilot_state.get("reviewer") or cfg["agents"]["reviewer"] or None

    rows = [r for r in (snapshot.get("tasks") or []) if isinstance(r, Mapping)]
    need_explain = any("why" not in r for r in rows)
    records = {tid: ctx.store.read_task(tid) for tid in catalog} if need_explain else {}
    run_index = None
    places = None
    landing_info = locks.landing_holder(ctx.store.root)
    accounts = ctx.accounts()
    now_at = at or clock.now()
    at_dt = clock.parse_time(now_at) or datetime.now(UTC)

    task_facts: list[domain_pilot.TaskPilotFact] = []
    running_count = 0
    for row in rows:
        tid = str(row["id"])
        state = str(row["state"])
        starting = bool(row.get("starting"))
        if state in RUNNING_STATES or starting:
            running_count += 1
        why_dict = row.get("why")
        if not isinstance(why_dict, Mapping):
            task_def = catalog.get(tid)
            if task_def is not None:
                if run_index is None:
                    run_index = runs.by_subject(ctx.store.root)
                if places is None:
                    places = locks.verify_places(ctx.store.root)
                why_dict = app_why.explain_task(
                    task_def,
                    records.get(tid),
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
                    liveness=row.get("liveness"),
                    broken=row.get("broken_link"),
                    statuses=row.get("review_status") or {},
                    ci=row.get("ci"),
                    scanning=row.get("code_scanning"),
                    pilot_held=pilot_state.get("held") if pilot_state.get("mode") != "copilot" else {},
                )
            else:
                why_dict = {"code": "unknown", "who": "nobody", "text": "", "next": ""}
        task_def = catalog.get(tid)
        integrate = (
            str(row["integrate"])
            if row.get("integrate")
            else (task_views.integrate_mode(task_def, dict(cfg)) if task_def else str(cfg["git"]["integrate"]))
        )
        limit_info = row.get("limit") if isinstance(row.get("limit"), Mapping) else None
        task_facts.append(domain_pilot.TaskPilotFact(
            id=tid,
            state=state,
            why_code=str(why_dict.get("code") or "unknown"),
            why_who=str(why_dict.get("who") or "nobody"),
            why_text=str(why_dict.get("text") or ""),
            why_next=str(why_dict.get("next") or ""),
            in_todo=bool(row.get("todo")) or tid in todo_order,
            todo_index=todo_order.get(tid),
            integrate=integrate,
            lead_provider=str(row["agent"]) if row.get("agent") else None,
            can_resume=bool(row.get("can_resume")),
            starting=starting,
            limit_provider=str(limit_info["provider"]) if limit_info and limit_info.get("provider") else None,
            limit_resets_at=str(limit_info["resets_at"]) if limit_info and limit_info.get("resets_at") else None,
        ))

    usage_map = _provider_usage_from_snapshot(
        snapshot.get("usage") if isinstance(snapshot.get("usage"), list) else None,
        accounts,
        task_facts,
        at_dt,
    )
    return domain_pilot.PilotFacts(
        tasks=tuple(task_facts),
        running_count=running_count,
        effective_max_running=effective_max,
        quota_threshold=quota_threshold,
        default_lead=str(default_lead) if default_lead else None,
        default_reviewer=str(default_reviewer) if default_reviewer else None,
        usage=usage_map,
        snapshot_error=None,
        lock_held=lock_held,
        active_action=active_action,
        landing_task=str(landing_info["task"]) if landing_info and landing_info.get("task") else None,
    )


def execute_action(
    action: str,
    task_id: str,
    ctx: Context,
    pilot_state: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Run one Pilot action through the exact same app functions used by the CLI/board."""
    pilot_ctx = Context(ctx.main_checkout, TaskStore(ctx.store.root, {"via": "pilot"}))
    if ctx._accounts is not None:
        pilot_ctx.use_accounts(ctx._accounts)
    if ctx.known_base() is not None:
        pilot_ctx.use_base(ctx.known_base() or "")

    if action == "start":
        lead = pilot_state.get("lead") or None
        reviewer = pilot_state.get("reviewer") or None
        reviewers.launch_choices(lead, reviewer, pilot_ctx)
        _, warnings = task_claim.claim(task_id, pilot_ctx)
        data, more = task_launch.launch(task_id, lead, reviewer, pilot_ctx, note=PILOT_LEAD_NOTE)
        return data, warnings + more
    if action == "resume":
        return task_resume.resume(task_id, pilot_ctx, relaunch=False)
    if action == "publish":
        return task_publish.publish(task_id, pilot_ctx, wait_ci=0)
    raise FactoryError("not_supported", f"Pilot action '{action}' is not yet enabled", EXIT_PRECONDITION)


def _pilot_next(
    ctx: Context,
    rows: list[dict[str, Any]],
    usage_entries: list[dict[str, Any]] | None,
    cfg: Mapping[str, Any],
    plan: Mapping[str, Any],
    pilot_state: Mapping[str, Any],
    *,
    active_action: tuple[str, str] | None = None,
) -> tuple[domain_pilot.PilotFacts, domain_pilot.Decision]:
    snapshot = {"tasks": rows, "usage": usage_entries or []}
    facts = facts_from_snapshot(snapshot, ctx, pilot_state, cfg=cfg, plan=plan, active_action=active_action)
    return facts, domain_pilot.decide(facts, pilot_state, clock.now())


def board_payload(
    ctx: Context,
    rows: list[dict[str, Any]],
    usage_entries: list[dict[str, Any]] | None,
    cfg: Mapping[str, Any],
    plan: Mapping[str, Any],
    *,
    active_action: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """The `pilot` object included in `/api/board`."""
    pilot_state, warning = store_pilot.load(ctx.store.root)
    max_running, max_source = _effective_max(pilot_state, cfg)
    facts, decision = _pilot_next(ctx, rows, usage_entries, cfg, plan, pilot_state, active_action=active_action)
    engine = store_pilot.engine_status(ctx.store.root)
    if warning and not engine.get("error"):
        engine = {**engine, "error": warning}
    return {
        "mode": pilot_state["mode"],
        "paused": pilot_state["paused"],
        "max_running": max_running,
        "max_running_source": max_source,
        "quota_threshold": int(pilot_state.get("quota_threshold") or domain_pilot.DEFAULT_QUOTA_THRESHOLD),
        "running": facts.running_count,
        "next": decision["next"],
        "engine": {
            "alive": engine["alive"],
            "running": engine["running"],
            "last_tick_at": engine["last_tick_at"],
            "error": engine["error"],
        },
        "recent": store_pilot.read_log(ctx.store.root, limit=20),
    }


def _collect_rows_for_status(ctx: Context, cfg: dict[str, Any], plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    catalog = task_catalog.catalog(ctx, sync=False)
    todo_set = {t for t in plan.get("todo") or [] if isinstance(t, str)}
    records = {tid: ctx.store.read_task(tid) for tid in catalog}
    run_index = runs.by_subject(ctx.store.root)
    places = locks.verify_places(ctx.store.root)
    landing_info = locks.landing_holder(ctx.store.root)
    accounts = ctx.accounts()
    now_at = clock.now()
    pstate = store_pilot.read(ctx.store.root)
    held = pstate.get("held") if pstate.get("mode") != "copilot" else {}
    rows: list[dict[str, Any]] = []
    for tid, task in catalog.items():
        record = records[tid]
        if record:
            state = str(record["state"])
        elif task.get("approved") and all(
            (dep_rec := records.get(d)) is not None and dep_rec.get("state") == "done"
            for d in task.get("depends_on") or ()
        ):
            state = "ready"
        else:
            state = "pending"
        why_dict = app_why.explain_task(
            task, record, ctx,
            cfg=cfg, at=now_at, all_tasks=catalog, records=records,
            run_index=run_index, planning_doc=plan, verify_places=places,
            landing=landing_info, accounts=accounts, ask_ci=False, ask_base=False,
            pilot_held=held,
        )
        attempt: Mapping[str, Any] = record["attempts"][-1] if record and record.get("attempts") else {}
        rows.append({
            "id": tid,
            "state": state,
            "todo": state in ("pending", "ready") and tid in todo_set,
            "integrate": task_views.integrate_mode(task, cfg),
            "agent": attempt.get("agent"),
            "can_resume": record is not None and limits.can_resume(record, accounts),
            "limit": record.get("limit") if record else None,
            "starting": None,
            "why": why_dict,
        })
    return rows


def status(ctx: Context, *, full: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Pilot status for `swfactory pilot status [--full]`."""
    cfg = task_context.task_config(ctx)
    plan = planning.read(ctx.store.root)
    pilot_state, warning = store_pilot.load(ctx.store.root)
    warnings = [warning] if warning else []
    rows = _collect_rows_for_status(ctx, cfg, plan)
    max_running, max_source = _effective_max(pilot_state, cfg)
    facts, decision = _pilot_next(ctx, rows, None, cfg, plan, pilot_state)
    engine = store_pilot.engine_status(ctx.store.root)
    if warning and not engine.get("error"):
        engine = {**engine, "error": warning}
    held = [
        {"task": tid, **(entry if isinstance(entry, Mapping) else {})}
        for tid, entry in sorted((pilot_state.get("held") or {}).items())
    ]
    data: dict[str, Any] = {
        "mode": pilot_state["mode"],
        "paused": pilot_state["paused"],
        "max_running": max_running,
        "max_running_source": max_source,
        "quota_threshold": int(pilot_state.get("quota_threshold") or domain_pilot.DEFAULT_QUOTA_THRESHOLD),
        "engine": {
            "running": engine["running"],
            "pid": engine["pid"],
            "last_tick_at": engine["last_tick_at"],
            "error": engine["error"],
        },
        "running": facts.running_count,
        "next": {
            "task": decision["next"]["task"],
            "code": decision["next"]["code"],
            "text": decision["next"]["text"],
        },
        "held": held,
        "recent": store_pilot.read_log(ctx.store.root, limit=None if full else 20),
    }
    return data, warnings


def status_summary(
    ctx: Context,
    rows: list[dict[str, Any]],
    cfg: Mapping[str, Any],
    plan: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Summary for `swfactory status`; None when mode is copilot and the engine has no error."""
    pilot_state, warning = store_pilot.load(ctx.store.root)
    engine = store_pilot.engine_status(ctx.store.root)
    err = engine.get("error") or warning
    if pilot_state["mode"] == "copilot" and not err:
        return None
    max_running, _ = _effective_max(pilot_state, cfg)
    facts, decision = _pilot_next(ctx, rows, None, cfg, plan, pilot_state)
    return {
        "mode": pilot_state["mode"],
        "paused": pilot_state["paused"],
        "running": facts.running_count,
        "max_running": max_running,
        "next": {
            "task": decision["next"]["task"],
            "code": decision["next"]["code"],
            "text": decision["next"]["text"],
        },
        "engine": {
            "running": engine["running"],
            "pid": engine["pid"],
            "last_tick_at": engine["last_tick_at"],
            "error": err,
        },
    }


def set_mode(
    ctx: Context,
    mode: str,
    *,
    max_running: int | None = None,
    quota_threshold: int | None = None,
    changed_by: str = "cli",
) -> tuple[dict[str, Any], list[str]]:
    """Switch Pilot mode (`copilot` | `pilot`; `autopilot` refused in PR 1)."""
    if mode not in domain_pilot.MODES:
        raise FactoryError("usage_error", f"mode must be one of {', '.join(domain_pilot.MODES)}", EXIT_USAGE,
                           next="swfactory pilot mode --help")
    if mode == "autopilot":
        raise FactoryError("not_supported", "Autopilot mode is not yet implemented", EXIT_PRECONDITION)
    if max_running is not None and not 1 <= max_running <= 10:
        raise FactoryError("usage_error", "max_running must be between 1 and 10", EXIT_USAGE,
                           next="swfactory pilot mode --help")
    if quota_threshold is not None and not 50 <= quota_threshold <= 100:
        raise FactoryError("usage_error", "quota_threshold must be between 50 and 100", EXIT_USAGE,
                           next="swfactory pilot mode --help")
    if mode == "pilot" and task_context.opener(ctx).name == "manual":
        raise FactoryError(
            "manual_opener",
            "Pilot mode cannot start when [terminal] open resolves to 'manual'",
            EXIT_PRECONDITION,
            next="configure [terminal] open in .factory/config.toml (or start Orca / a terminal)",
        )

    cfg = task_context.task_config(ctx)
    if mode == "pilot" and not (store_pilot.read(ctx.store.root).get("lead") or cfg["agents"]["lead"]):
        raise FactoryError(
            "lead_missing",
            "Pilot needs to know which agent starts the tasks",
            EXIT_PRECONDITION,
            next='set it in .factory/config.toml: [agents] lead = "claude" (or codex, antigravity)',
        )

    def apply(state: dict[str, Any]) -> dict[str, Any]:
        mode_changed = state.get("mode") != mode
        state["mode"] = mode
        if mode_changed:
            state["paused"] = False
        state["tries"] = {}
        state["held"] = {}
        if max_running is not None:
            state["max_running"] = max_running
        if quota_threshold is not None:
            state["quota_threshold"] = quota_threshold
        state["changed_at"] = clock.now()
        state["changed_by"] = changed_by
        return state

    updated = store_pilot.update(ctx.store.root, apply)
    eff_max, source = _effective_max(updated, cfg)
    store_pilot.append_log(ctx.store.root, {
        "at": updated["changed_at"],
        "mode": updated["mode"],
        "action": "mode",
        "task": None,
        "outcome": "mode",
        "code": updated["mode"],
        **_mode_said(updated["mode"], eff_max),
        "changed_by": changed_by,
        "error": None,
    })
    return {
        "mode": updated["mode"],
        "paused": updated["paused"],
        "max_running": eff_max,
        "max_running_source": source,
        "quota_threshold": int(updated.get("quota_threshold") or domain_pilot.DEFAULT_QUOTA_THRESHOLD),
    }, []


def _said_fields(said: dict[str, Any]) -> dict[str, Any]:
    return {"text": said["text"], "msg": said["msg"]}


def _mode_said(mode: str, most: int) -> dict[str, Any]:
    if mode == "pilot":
        return _said_fields(say("Mode: Pilot, up to {n} at once.", n=most))
    if mode == "autopilot":
        return _said_fields(say("Mode: Autopilot, up to {n} at once.", n=most))
    return _said_fields(say("Mode: Copilot."))


def set_paused(ctx: Context, paused: bool, *, changed_by: str = "cli") -> tuple[dict[str, Any], list[str]]:
    """Pause or continue Pilot without starting the board daemon."""
    cfg = task_context.task_config(ctx)

    def apply(state: dict[str, Any]) -> dict[str, Any]:
        state["paused"] = paused
        if not paused:
            state["tries"] = {}
            state["held"] = {}
        state["changed_at"] = clock.now()
        state["changed_by"] = changed_by
        return state

    updated = store_pilot.update(ctx.store.root, apply)
    eff_max, source = _effective_max(updated, cfg)
    store_pilot.append_log(ctx.store.root, {
        "at": updated["changed_at"],
        "mode": updated["mode"],
        "action": "pause" if paused else "continue",
        "task": None,
        "outcome": "mode",
        "code": "paused" if paused else "continued",
        **_said_fields(say("Paused.") if paused else say("Continued.")),
        "changed_by": changed_by,
        "error": None,
    })
    return {
        "mode": updated["mode"],
        "paused": updated["paused"],
        "max_running": eff_max,
        "max_running_source": source,
    }, []
