"""Pilot mode, status, and board/CLI integration.

Fact gathering lives in `app/pilot_facts.py` and action execution in `app/pilot_actions.py`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.app import planning, task_catalog, task_context
from swfactory.app import why as app_why
from swfactory.app.pilot_actions import ACTIONS, execute_action
from swfactory.app.pilot_facts import RUNNING_STATES, UNSET, collect_facts, effective_max, facts_from_snapshot
from swfactory.app.task_context import Context
from swfactory.core import clock
from swfactory.core.languages import say
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError
from swfactory.domain import pilot as domain_pilot
from swfactory.domain import task_states
from swfactory.store import pilot as store_pilot
from swfactory.store import runs
from swfactory.store.state import State

__all__ = [
    "ACTIONS",
    "RUNNING_STATES",
    "activity_log",
    "board_payload",
    "collect_facts",
    "execute_action",
    "facts_from_snapshot",
    "pause_on_board_start",
    "request_merge",
    "set_mode",
    "set_paused",
    "status",
    "status_summary",
]

ACTIVITY_OUTCOMES = frozenset({"done", "held", "failed", "requested", "mode"})
ACTIVITY_LIMIT = 20


def activity_log(state_dir: Path, limit: int = ACTIVITY_LIMIT) -> list[dict[str, Any]]:
    """Fact entries from `pilot-log.jsonl` (newest first): actions taken, mode changes, holds,
    failures, merge requests and engine errors; omits `waiting`, `skipped` and routine engine chatter."""
    entries = store_pilot.read_log(state_dir, limit=None)
    facts: list[dict[str, Any]] = []
    for entry in reversed(entries):
        outcome = entry.get("outcome")
        if outcome in ACTIVITY_OUTCOMES or (outcome == "engine" and bool(entry.get("error"))):
            facts.append(entry)
            if len(facts) >= limit:
                break
    return facts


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
        "merge_requests": sorted(pilot_state["merge_requests"]),
        "next": decision["next"],
        "engine": {
            "alive": engine["alive"],
            "running": engine["running"],
            "last_tick_at": engine["last_tick_at"],
            "error": engine["error"],
        },
        "recent": store_pilot.read_log(ctx.store.root, limit=20),
        "activity": activity_log(ctx.store.root),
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
        "merge_requests": sorted(pilot_state["merge_requests"]),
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
    """Summary for `swfactory status`; None when mode is copilot with no merge requested and no engine error."""
    pilot_state, warning = store_pilot.load(ctx.store.root)
    engine = store_pilot.engine_status(ctx.store.root)
    err = engine.get("error") or warning
    if pilot_state["mode"] == "copilot" and not pilot_state["merge_requests"] and not err:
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
        "merge_requests": sorted(pilot_state["merge_requests"]),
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
    """Switch the mode (`copilot` | `autopilot`); `autopilot` requires `confirm=True`."""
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
    if mode == "autopilot" and task_context.opener(ctx).name == "manual":
        raise FactoryError(
            "manual_opener",
            "Autopilot cannot start when [terminal] open resolves to 'manual'",
            EXIT_PRECONDITION,
            next="configure [terminal] open in .factory/config.toml (or start Orca / a terminal)",
        )

    cfg = task_context.task_config(ctx)
    if mode == "autopilot" and not (store_pilot.read(ctx.store.root).get("lead") or cfg["agents"]["lead"]):
        raise FactoryError(
            "lead_missing",
            "Autopilot needs to know which agent starts the tasks",
            EXIT_PRECONDITION,
            next='choose it in the board\'s ⚙ Config, or set .factory/config.toml: [agents] lead = "claude" '
                 "(or codex, antigravity)",
        )

    broken = store_pilot.load(ctx.store.root)[1] if mode == "copilot" else None
    settings_only = False
    changed: list[tuple[str, dict[str, Any]]] = []

    def apply(state: dict[str, Any]) -> dict[str, Any]:
        nonlocal settings_only
        mode_changed = state.get("mode") != mode
        # A new limit or threshold alone is not a fresh start: retries stay.
        settings_only = not mode_changed and (max_running is not None or quota_threshold is not None)
        if max_running is not None and max_running != state.get("max_running"):
            changed.append(("max_running", say("Up to {n} at once.", n=max_running)))
        if quota_threshold is not None and quota_threshold != state.get("quota_threshold"):
            changed.append(("quota_threshold", say("Quota threshold: {n} %.", n=quota_threshold)))
        state["mode"] = mode
        if mode_changed:
            state["paused"] = False
        if not settings_only:
            state["revision"] += 1
            state["tries"] = {}
        if max_running is not None:
            state["max_running"] = max_running
        if quota_threshold is not None:
            state["quota_threshold"] = quota_threshold
        state["changed_at"] = clock.now()
        state["changed_by"] = changed_by
        return state

    updated = store_pilot.update(ctx.store.root, apply, recover=mode == "copilot")
    eff_max, source = effective_max(updated, cfg)
    lines = [] if settings_only else [("mode", updated["mode"], _mode_said(updated["mode"], eff_max))]
    # the mode's own line already says how many at once
    lines += [("settings", code, _said_fields(said)) for code, said in changed
              if settings_only or code != "max_running"]
    for action, code, fields in lines:
        store_pilot.append_log(ctx.store.root, {
            "at": updated["changed_at"],
            "mode": updated["mode"],
            "action": action,
            "task": None,
            "outcome": "mode",
            "code": code,
            **fields,
            "changed_by": changed_by,
            "error": None,
        })
    warnings = [f"{broken}; the old file is kept as pilot.json.bak"] if broken else []
    return {
        "mode": updated["mode"],
        "paused": updated["paused"],
        "max_running": eff_max,
        "max_running_source": source,
        "quota_threshold": int(updated.get("quota_threshold") or domain_pilot.DEFAULT_QUOTA_THRESHOLD),
    }, warnings


def retry(ctx: Context, task: str, *, changed_by: str = "cli") -> tuple[dict[str, Any], list[str]]:
    """Clear the hold and the failed tries of one task, so Pilot attempts it again."""
    found = False

    def apply(state: dict[str, Any]) -> dict[str, Any]:
        nonlocal found
        keys = [key for key in state["tries"] if key.partition(" ")[0] == task]
        found = state["held"].pop(task, None) is not None or bool(keys)
        for key in keys:
            state["tries"].pop(key)
        if found:
            state["changed_by"] = changed_by
        return state

    store_pilot.update(ctx.store.root, apply)
    return {"task": task, "retried": found}, []


def request_merge(ctx: Context, task_id: str, *, changed_by: str = "cli") -> tuple[dict[str, Any], list[str]]:
    """Ask the engine to merge a finished task: it merges once CI and the review gates pass, in both modes.
    The request covers the work the task has now; asking again also clears an earlier failure."""
    task, record = task_catalog.started_task(task_id, ctx)
    if record["state"] == "done":
        return {"task": task_id, "state": "done", "merge_requested": False}, [f"{task_id} was already merged"]
    if record["state"] != "to_merge":
        task_states.reject(record, "merge", f"it is {record['state']}; only a finished task can be merged")
    if not git.has_remote("origin", ctx.main_checkout):
        workspace = record["workspace"]
        assert workspace is not None
        branch = workspace["branch"]
        raise FactoryError("no_remote", f"there is no `origin` remote, so there is no pull request: merge {branch} "
                           "into the base branch yourself", EXIT_PRECONDITION)
    if record.get("merge_failed"):  # asking again tries again
        def forget(state: State) -> State:
            state.pop("merge_failed", None)
            return state

        record = ctx.store.update_task(task_id, forget, "merge_retry")
    held = {tid: entry for tid, entry in (store_pilot.read(ctx.store.root).get("held") or {}).items()
            if tid != task_id}
    found = app_why.explain_task(task, record, ctx, ask_ci=True, pilot_held=held)
    if found["code"] in domain_pilot.REQUEST_BLOCKERS:
        raise FactoryError("merge_blocked", f"{task_id} cannot be merged: {found['text']} {found['next']}",
                           EXIT_PRECONDITION, next=found.get("command"))
    commits = record.get("commits") or []

    def apply(state: dict[str, Any]) -> dict[str, Any]:
        state["merge_requests"][task_id] = {"at": clock.now(), "by": changed_by,
                                            "commit": commits[-1] if commits else None}
        state["held"].pop(task_id, None)
        state["tries"].pop(f"{task_id} merge", None)
        return state

    updated = store_pilot.update(ctx.store.root, apply)
    store_pilot.append_log(ctx.store.root, {
        "at": updated["merge_requests"][task_id]["at"],
        "mode": updated["mode"],
        "action": "merge",
        "task": task_id,
        "outcome": "requested",
        "code": None,
        **_said_fields(say("Merge of {task} requested.", task=task_id)),
        "changed_by": changed_by,
        "error": None,
    })
    return {"task": task_id, "state": "to_merge", "merge_requested": True}, []


def _said_fields(said: dict[str, Any]) -> dict[str, Any]:
    return {"text": said["text"], "msg": said["msg"]}


def _mode_said(mode: str, most: int) -> dict[str, Any]:
    if mode == "autopilot":
        return _said_fields(say("Mode: Autopilot, up to {n} at once.", n=most))
    return _said_fields(say("Mode: Copilot."))


def _write_paused(
    ctx: Context,
    paused: bool,
    *,
    changed_by: str,
    said: dict[str, Any],
) -> dict[str, Any]:
    cfg = task_context.task_config(ctx)

    def apply(state: dict[str, Any]) -> dict[str, Any]:
        state["paused"] = paused
        state["revision"] += 1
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
        **_said_fields(said),
        "changed_by": changed_by,
        "error": None,
    })
    return {
        "mode": updated["mode"],
        "paused": updated["paused"],
        "max_running": eff_max,
        "max_running_source": source,
    }


def set_paused(ctx: Context, paused: bool, *, changed_by: str = "cli") -> tuple[dict[str, Any], list[str]]:
    """Pause or continue Pilot without starting the board daemon."""
    said = say("Paused.") if paused else say("Continued.")
    return _write_paused(ctx, paused, changed_by=changed_by, said=said), []


def pause_on_board_start(ctx: Context) -> bool:
    """Pause Autopilot when the board starts so it never acts until the person continues."""
    state, _ = store_pilot.load(ctx.store.root)
    if state["mode"] != "autopilot" or state["paused"]:
        return False
    _write_paused(ctx, True, changed_by="board", said=say("Paused when the board started."))
    return True
