"""Pilot mode, status, and board/CLI integration.

Fact gathering lives in `app/pilot_facts.py` and action execution in `app/pilot_actions.py`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from swfactory.app import planning, task_context
from swfactory.app.pilot_actions import ACTIONS, PILOT_LEAD_NOTE, execute_action
from swfactory.app.pilot_facts import UNSET, RUNNING_STATES, collect_facts, effective_max, facts_from_snapshot
from swfactory.app.task_context import Context
from swfactory.core import clock
from swfactory.core.languages import say
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError
from swfactory.domain import pilot as domain_pilot
from swfactory.store import pilot as store_pilot
from swfactory.store import runs
from swfactory.store.state import State

__all__ = [
    "ACTIONS",
    "PILOT_LEAD_NOTE",
    "RUNNING_STATES",
    "board_payload",
    "collect_facts",
    "execute_action",
    "facts_from_snapshot",
    "set_mode",
    "set_paused",
    "status",
    "status_summary",
]


def _pilot_next(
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
    active_action: tuple[str, str] | None = None,
) -> tuple[domain_pilot.PilotFacts, domain_pilot.Decision]:
    facts = collect_facts(
        ctx,
        pilot_state,
        rows=rows,
        usage_entries=usage_entries,
        cfg=cfg,
        plan=plan,
        catalog=catalog,
        records=records,
        run_index=run_index,
        places=places,
        landing=landing,
        accounts=accounts,
        active_action=active_action,
    )
    return facts, domain_pilot.decide(facts, pilot_state, clock.now())


def board_payload(
    ctx: Context,
    rows: list[dict[str, Any]],
    usage_entries: list[dict[str, Any]] | None,
    cfg: Mapping[str, Any],
    plan: Mapping[str, Any],
    *,
    active_action: tuple[str, str] | None = None,
    catalog: Mapping[str, Mapping[str, Any]] | None = None,
    records: Mapping[str, State | None] | None = None,
    run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
    landing: Mapping[str, Any] | None = UNSET,
) -> dict[str, Any]:
    """The `pilot` object included in `/api/board`; the board passes what it already read."""
    pilot_state, warning = store_pilot.load(ctx.store.root)
    max_running, max_source = effective_max(pilot_state, cfg)
    facts, decision = _pilot_next(
        ctx, pilot_state, rows=rows, usage_entries=usage_entries, cfg=cfg, plan=plan, active_action=active_action,
        catalog=catalog, records=records, run_index=run_index, landing=landing,
    )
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


def status(ctx: Context, *, full: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Pilot status for `swfactory pilot status [--full]`."""
    cfg = task_context.task_config(ctx)
    plan = planning.read(ctx.store.root)
    pilot_state, warning = store_pilot.load(ctx.store.root)
    warnings = [warning] if warning else []
    max_running, max_source = effective_max(pilot_state, cfg)
    facts, decision = _pilot_next(ctx, pilot_state, cfg=cfg, plan=plan)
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
    *,
    catalog: Mapping[str, Mapping[str, Any]] | None = None,
    records: Mapping[str, State | None] | None = None,
    run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
    places: Mapping[str, Mapping[str, Any]] | None = None,
    landing: Mapping[str, Any] | None = None,
    accounts: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Summary for `swfactory status`; None when mode is copilot and the engine has no error."""
    pilot_state, warning = store_pilot.load(ctx.store.root)
    engine = store_pilot.engine_status(ctx.store.root)
    err = engine.get("error") or warning
    if pilot_state["mode"] == "copilot" and not err:
        return None
    max_running, _ = effective_max(pilot_state, cfg)
    facts, decision = _pilot_next(
        ctx,
        pilot_state,
        rows=rows,
        cfg=cfg,
        plan=plan,
        catalog=catalog,
        records=records,
        run_index=run_index,
        places=places,
        landing=landing,
        accounts=accounts,
    )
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
    confirm: bool = False,
    changed_by: str = "cli",
) -> tuple[dict[str, Any], list[str]]:
    """Switch Pilot mode (`copilot` | `pilot` | `autopilot`); `autopilot` requires `confirm=True`."""
    if mode not in domain_pilot.MODES:
        raise FactoryError("usage_error", f"mode must be one of {', '.join(domain_pilot.MODES)}", EXIT_USAGE,
                           next="swfactory pilot mode --help")
    if mode == "autopilot" and not confirm and store_pilot.read(ctx.store.root).get("mode") != "autopilot":
        said = say("Autopilot merges pull requests on its own; pass --confirm to turn it on.")
        raise FactoryError("confirm_required", str(said["text"]), EXIT_PRECONDITION,
                           next="swfactory pilot mode autopilot --confirm")
    if max_running is not None and not 1 <= max_running <= 10:
        raise FactoryError("usage_error", "max_running must be between 1 and 10", EXIT_USAGE,
                           next="swfactory pilot mode --help")
    if quota_threshold is not None and not 50 <= quota_threshold <= 100:
        raise FactoryError("usage_error", "quota_threshold must be between 50 and 100", EXIT_USAGE,
                           next="swfactory pilot mode --help")
    if mode in ("pilot", "autopilot") and task_context.opener(ctx).name == "manual":
        raise FactoryError(
            "manual_opener",
            "Pilot mode cannot start when [terminal] open resolves to 'manual'",
            EXIT_PRECONDITION,
            next="configure [terminal] open in .factory/config.toml (or start Orca / a terminal)",
        )

    cfg = task_context.task_config(ctx)
    if mode in ("pilot", "autopilot") and not (store_pilot.read(ctx.store.root).get("lead") or cfg["agents"]["lead"]):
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
    eff_max, source = effective_max(updated, cfg)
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
    eff_max, source = effective_max(updated, cfg)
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
