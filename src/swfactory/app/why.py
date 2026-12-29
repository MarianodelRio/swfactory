"""Gather facts from swfactory state and explain tasks and changes via `domain.why`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from swfactory.adapters import names
from swfactory.app import (
    activity,
    design,
    limits,
    planning,
    review_status,
    task_approvals,
    task_cards,
    task_catalog,
    task_cleanup,
    task_context,
    task_remote_checks,
    task_views,
)
from swfactory.app.task_context import Context
from swfactory.core.clock import now as clock_now
from swfactory.core.clock import parse_time
from swfactory.domain import design_model, limit_text, review_policy, task_states
from swfactory.domain.card import Card
from swfactory.domain.why import RunFact, TaskFacts, Why
from swfactory.domain.why import explain_task as domain_explain_task
from swfactory.domain.why_planning import ChangeFacts, IdeaFacts, designer_busy
from swfactory.domain.why_planning import explain_change as domain_explain_change
from swfactory.domain.why_planning import explain_idea as domain_explain_idea
from swfactory.store import locks, runs
from swfactory.store import pilot as store_pilot
from swfactory.store.state import State

_UNSET: Any = object()


def compact_why(why: Why) -> dict[str, Any]:
    """`Why` for compact `--json`: drops `msg`, `next_msg`, and `None` fields."""
    return {k: v for k, v in why.items() if k not in ("msg", "next_msg") and v is not None}


def compact_card(card: Card) -> dict[str, Any]:
    """`Card` for compact `--json`: drops the translation keys and `None` fields."""
    return {k: v for k, v in card.items() if k not in ("state_msg", "cause_msg") and v is not None}


def _run_fact(run: runs.Run | None, *, at: str | None = None) -> RunFact | None:
    if run is None:
        return None
    state = activity.run_state(run)
    if state == "waiting":
        detail = run.get("notification")
    elif state == "asking":
        detail = run.get("question") or run.get("last_message")
    elif state in ("limited", "error", "setup_failed"):
        detail = ((run.get("last_message") or run.get("error")) if run.get("error_kind") == "account"
                  else (run.get("error") or run.get("last_message")))
    else:
        detail = run.get("last_message")
    subagent_running = runs.has_open_subagent(run, parse_time(at))
    return RunFact(
        id=run["id"],
        role=run["role"],
        state=state,
        liveness=runs.liveness(run),
        provider_name=names.NAMES.get(run["provider"], run["provider"]),
        error_kind=run.get("error_kind"),
        detail=detail,
        question=run.get("question"),
        end_reason=run.get("end_reason"),
        created_at=run.get("created_at"),
        last_event_at=run.get("last_event_at"),
        ended_at=run.get("ended_at"),
        has_session=bool(run.get("session_id")),
        subagent_running=subagent_running,
    )


def _task_runs(
    task_id: str,
    record: State | None,
    root: Path,
    run_index: dict[tuple[str, str], list[runs.Run]],
    *,
    at: str | None = None,
) -> tuple[RunFact | None, RunFact | None]:
    mine = run_index.get(("task", task_id), [])
    attempt = record["attempts"][-1]["id"] if record and record.get("attempts") else None
    run_id = record["attempts"][-1].get("run") if record and record.get("attempts") else None
    lead = next((r for r in mine if r["id"] == run_id), None) if run_id else None
    if lead is None:
        leads = [r for r in mine if r["role"] == "lead"]
        lead = leads[-1] if leads else None
    reviewers = [r for r in mine if r["role"] == "reviewer"
                 and (r.get("attempt") == attempt or runs.liveness(r) == "alive")]
    reviewer = reviewers[-1] if reviewers else None
    return _run_fact(lead, at=at), _run_fact(reviewer, at=at)


def _task_state(task: Mapping[str, Any], record: State | None, records: Mapping[str, State | None]) -> str:
    if record is not None:
        return str(record["state"])
    if not task.get("approved"):
        return "pending"
    for dep_id in task.get("depends_on") or ():
        dep_rec = records.get(dep_id)
        if dep_rec is None or dep_rec["state"] != "done":
            return "pending"
    return "ready"


def _merge_failed(record: State | None) -> Mapping[str, Any] | None:
    """Why the last merge of the finished work the task has now failed, if it did."""
    failed = record.get("merge_failed") if record else None
    commits = (record.get("commits") if record else None) or []
    return failed if failed and failed.get("commit") == (commits[-1] if commits else None) else None


def build_task_facts(
    task: Mapping[str, Any],
    record: State | None,
    ctx: Context,
    *,
    cfg: dict[str, Any],
    all_tasks: Mapping[str, Mapping[str, Any]],
    records: Mapping[str, State | None],
    run_index: dict[tuple[str, str], list[runs.Run]],
    planning_doc: Mapping[str, Any],
    verify_places: Mapping[str, Mapping[str, Any]],
    landing: Mapping[str, Any] | None,
    accounts: dict[str, Any] | None,
    ask_ci: bool = False,
    ask_base: bool = True,
    liveness: str | None = None,
    broken: bool | None = None,
    statuses: Mapping[str, str] | None = None,
    ci: Mapping[str, Any] | None = None,
    scanning: Mapping[str, Any] | None = None,
    merge_wait_error: str | None = None,
    merge_wait_checked_at: str | None = None,
    start_failed: Mapping[str, Any] | None = None,
    starting_since: str | None = None,
    pilot_held: Mapping[str, Any] | None = None,
    sensitive: list[dict[str, Any]] | None = None,
    unpublished: bool | None = None,
    _visited: frozenset[str] = frozenset(),
    facts_cache: dict[str, TaskFacts] | None = None,
    task_extras: Mapping[str, Mapping[str, Any]] | None = None,
    at: str | None = None,
) -> TaskFacts:
    task_id = str(task["id"])
    if facts_cache is not None and task_id in facts_cache:
        return facts_cache[task_id]
    if task_extras is not None and (extra := task_extras.get(task_id)) is not None:
        if liveness is None:
            liveness = extra.get("liveness")
        if broken is None:
            broken = extra.get("broken")
        if statuses is None:
            statuses = extra.get("statuses")
        if ci is None:
            ci = extra.get("ci")
        if scanning is None:
            scanning = extra.get("scanning")
        if merge_wait_error is None:
            merge_wait_error = extra.get("merge_wait_error")
        if merge_wait_checked_at is None:
            merge_wait_checked_at = extra.get("merge_wait_checked_at")
        if start_failed is None:
            start_failed = extra.get("start_failed")
        if starting_since is None:
            starting_since = extra.get("starting_since")
        if pilot_held is None:
            pilot_held = extra.get("pilot_held")
        if sensitive is None:
            sensitive = extra.get("sensitive")
        if unpublished is None:
            unpublished = extra.get("unpublished")
    state = _task_state(task, record, records)
    depends_on = tuple(str(d) for d in (task.get("depends_on") or ()))
    dep_states: dict[str, str] = {}
    dep_facts: dict[str, TaskFacts] = {}
    cycle_hit = False
    if state in ("pending", "ready") and depends_on:
        next_visited = _visited | {task_id}
        for dep_id in depends_on:
            dep_rec = records.get(dep_id)
            dep_task = all_tasks.get(dep_id)
            dep_states[dep_id] = _task_state(dep_task, dep_rec, records) if dep_task else (
                str(dep_rec["state"]) if dep_rec else "pending")
            if dep_task and dep_states[dep_id] != "done":
                if dep_id in next_visited:
                    cycle_hit = True
                elif facts_cache is not None and dep_id in facts_cache:
                    dep_facts[dep_id] = facts_cache[dep_id]
                else:
                    dep_facts[dep_id] = build_task_facts(
                        dep_task, dep_rec, ctx,
                        cfg=cfg, all_tasks=all_tasks, records=records,
                        run_index=run_index, planning_doc=planning_doc,
                        verify_places=verify_places, landing=landing, accounts=accounts,
                        ask_ci=False, ask_base=ask_base, _visited=next_visited,
                        facts_cache=facts_cache, task_extras=task_extras, at=at,
                    )

    entered_at = ctx.store.entered_at(task_id) if record is not None and state != "done" else None
    todo = set(planning_doc.get("todo") or [])
    lead_run, reviewer_run = _task_runs(task_id, record, ctx.store.root, run_index, at=at)
    if liveness is None and record is not None and state in task_states.WORKING:
        run_id = record["attempts"][-1].get("run") if record.get("attempts") else None
        liveness = runs.liveness_of(ctx.store.root, run_id)
    if broken is None and record is not None:
        broken = bool(task_views.broken_link(record))

    limit_data = record.get("limit") if record else None
    limit_name = None
    limit_until = None
    limit_resets_at = None
    limit_seen_at = None
    limit_can_resume = None
    if limit_data:
        provider = str(limit_data.get("provider") or "")
        limit_name = names.NAMES.get(provider, provider or "Agent")
        limit_resets_at = limit_data.get("resets_at")
        limit_until = limit_text.clock(limit_resets_at)
        limit_seen_at = limit_data.get("seen_at")
        if accounts is not None and record is not None:
            limit_can_resume = limits.can_resume(record, accounts)

    busy = False
    if state == "blocked" and record and record.get("blocked_reason") == task_states.DESIGN_CHANGE_REQUESTED:
        busy = designer_busy(_change_designer(run_index, str(task["change"]), planning_doc, at=at))

    sensitive_waiting = None
    sensitive_expired = None
    if record is not None and state in task_views.ACTIVE and (sensitive is not None or record.get("workspace")):
        sens = sensitive if sensitive is not None else task_approvals.sensitive_shown(task_id, record, ctx)
        if record.get("approval_wait"):
            waiting_item = next((c for c in sens if c.get("state") != "approved"), None)
            if waiting_item:
                sensitive_waiting = str(waiting_item["category"])
        expired_item = next((c for c in sens if c.get("state") == "outdated"), None)
        if expired_item:
            sensitive_expired = str(expired_item["category"])

    place = verify_places.get(task_id) or {}
    pause_note = next(
        (n for n in (record.get("notes") or []) if not n.get("read") and n.get("pause")),
        None,
    ) if record else None

    if statuses is None and record is not None and state in (*task_states.WORKING, "to_merge"):
        statuses = review_status.gates(dict(task), record, cfg, ctx)
    rev_state = (statuses or {}).get(review_policy.REVIEW)
    # A lead that ended its turn while its review runs waits for the review: it neither finished nor asks.
    if rev_state in task_states.UNFINISHED_RUNS and lead_run is not None and lead_run.state in ("idle", "asking"):
        lead_run = replace(lead_run, state="waiting_review")
    rev_runs = review_status.review_runs_of(record) if record else []
    last_rev = rev_runs[-1] if rev_runs else None

    checks_failed: tuple[str, ...] = ()
    checks_failed_at = None
    checks_data = record.get("checks") if record else None
    if record is not None and state in task_states.WORKING and checks_data and checks_data.get("status") == "failed":
        results = checks_data.get("results") or {}
        failed_names = tuple(k for k, v in results.items() if v != "passed")
        checks_failed = failed_names or ("checks",)
        checks_failed_at = checks_data.get("at")

    open_rw = task_cards.open_rework(record) if record and state in task_views.ACTIVE else None
    cp = record.get("last_checkpoint") if record else None
    attempt = task_cards.last_attempt(record)
    pr = record.get("pull_request") if record else None

    ci_checked = False
    ci_state = None
    ci_error = None
    scanning_blocked_count = 0
    scanning_pending = False
    if state == "to_merge" and record is not None:
        if ci is None and ask_ci and record.get("published_at") and pr and not pr.get("closed"):
            ci = task_remote_checks.ci_status(record, ctx)
        if ci is not None:
            ci_checked = True
            raw_ci = ci.get("status")
            if raw_ci in ("failed", "pending", "passed"):
                ci_state = str(raw_ci)
            elif raw_ci == "unreadable":
                ci_error = str(ci.get("error") or "")
        elif ask_ci:
            ci_checked = True
        if scanning is None and ask_ci and record.get("published_at") and pr and not pr.get("closed"):
            scanning = task_remote_checks.code_scanning_status(record, ctx)
        if scanning is not None:
            if scanning.get("blocked"):
                scanning_blocked_count = int(scanning.get("count") or 0)
            if scanning.get("mode") == "block" and scanning.get("status") == "pending":
                scanning_pending = True

    held_entry = (pilot_held or {}).get(task_id) if isinstance(pilot_held, Mapping) else None
    if not isinstance(held_entry, Mapping):
        held_entry = None
    facts = TaskFacts(
        id=task_id,
        change=str(task["change"]),
        state=state,
        approved=bool(task.get("approved", True)),
        depends_on=depends_on,
        dep_states=dep_states,
        dep_facts=dep_facts,
        in_todo=task_id in todo,
        cleanup_pending=task_cleanup.cleanup_pending(record, cfg) if state == "done" else False,
        merged_at=record.get("merged_at") if record else None,
        entered_at=entered_at,
        broken_link=bool(broken),
        blocked_reason=record.get("blocked_reason") if record else None,
        blocked_suggestion=record.get("blocked_suggestion") if record else None,
        designer_busy=busy,
        limit_name=limit_name,
        limit_until=limit_until,
        limit_resets_at=limit_resets_at,
        limit_seen_at=limit_seen_at,
        limit_can_resume=limit_can_resume,
        liveness=liveness,
        lead_run=lead_run,
        reviewer_run=reviewer_run,
        start_failed_reason=start_failed.get("reason") if start_failed else None,
        start_failed_at=start_failed.get("at") if start_failed else None,
        pilot_held_action=str(held_entry["action"]) if held_entry and held_entry.get("action") else None,
        pilot_held_error=str(held_entry.get("error") or "") if held_entry else None,
        pilot_held_at=str(held_entry["at"]) if held_entry and held_entry.get("at") else None,
        pilot_held_code=str(held_entry["code"]) if held_entry and held_entry.get("code") else None,
        starting_since=starting_since,
        sensitive_waiting=sensitive_waiting,
        sensitive_expired=sensitive_expired,
        verify_state=place.get("state"),
        verify_position=place.get("position"),
        verify_step=place.get("step"),
        verify_since=place.get("since"),
        pause_requested_at=pause_note.get("at") if pause_note else None,
        review_status=rev_state,
        review_round=len(rev_runs) or 1,
        review_id=last_rev["id"] if last_rev else None,
        review_requested_at=last_rev.get("requested_at") if last_rev else None,
        review_completed_at=last_rev.get("completed_at") if last_rev else None,
        reviewer_ended_at=reviewer_run.ended_at if reviewer_run else None,
        checks_failed=checks_failed,
        checks_failed_at=checks_failed_at,
        rework_round=open_rw.get("round") if open_rw else None,
        rework_at=open_rw.get("at") if open_rw else None,
        checkpoint_at=cp.get("at") if cp else None,
        checkpoint_next=cp.get("next") if cp else None,
        attempt_started_at=attempt.get("started_at"),
        unpublished=unpublished if unpublished is not None else task_views.unpublished(record),
        published_at=record.get("published_at") if record else None,
        base_branch=task_views.base_name(ctx, ask=ask_base),
        pr_number=pr.get("number") if pr else None,
        pr_closed=bool(pr.get("closed")) if pr else False,
        landing_since=landing.get("started_at") if landing and landing.get("task") == task_id else None,
        ci_checked=ci_checked,
        ci_state=ci_state,
        ci_error=ci_error,
        scanning_blocked_count=scanning_blocked_count,
        scanning_pending=scanning_pending,
        merge_wait_error=merge_wait_error,
        merge_wait_checked_at=merge_wait_checked_at,
        merge_failed=_merge_failed(record),
    )
    if facts_cache is not None and not cycle_hit:
        facts_cache[task_id] = facts
    return facts


def explain_task(
    task: Mapping[str, Any],
    record: State | None,
    ctx: Context,
    *,
    cfg: dict[str, Any] | None = None,
    at: str | None = None,
    all_tasks: Mapping[str, Mapping[str, Any]] | None = None,
    records: Mapping[str, State | None] | None = None,
    run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
    planning_doc: Mapping[str, Any] | None = None,
    verify_places: Mapping[str, Mapping[str, Any]] | None = None,
    landing: Mapping[str, Any] | None = _UNSET,
    accounts: dict[str, Any] | None = None,
    ask_ci: bool = False,
    ask_base: bool = True,
    liveness: str | None = None,
    broken: bool | None = None,
    statuses: Mapping[str, str] | None = None,
    ci: Mapping[str, Any] | None = None,
    scanning: Mapping[str, Any] | None = None,
    merge_wait_error: str | None = None,
    merge_wait_checked_at: str | None = None,
    start_failed: Mapping[str, Any] | None = None,
    starting_since: str | None = None,
    pilot_held: Mapping[str, Any] | None = None,
    sensitive: list[dict[str, Any]] | None = None,
    unpublished: bool | None = None,
    facts_cache: dict[str, TaskFacts] | None = None,
    task_extras: Mapping[str, Mapping[str, Any]] | None = None,
) -> Why:
    """Explain one task's current state."""
    cfg = cfg or task_context.task_config(ctx)
    all_tasks = all_tasks if all_tasks is not None else task_catalog.catalog(ctx, sync=False)
    if records is None:
        records = {tid: ctx.store.read_task(tid) for tid in all_tasks}
    run_index = run_index if run_index is not None else runs.by_subject(ctx.store.root)
    planning_doc = planning_doc if planning_doc is not None else planning.read(ctx.store.root)
    verify_places = verify_places if verify_places is not None else locks.verify_places(ctx.store.root)
    resolved_landing: Mapping[str, Any] | None = (
        locks.landing_holder(ctx.store.root) if landing is _UNSET else landing
    )
    if pilot_held is None:
        pilot_held = store_pilot.read(ctx.store.root).get("held") or {}
    task_id = str(task["id"])
    now_at = at or clock_now()
    if facts_cache is not None and task_id in facts_cache:
        facts = facts_cache[task_id]
    else:
        facts = build_task_facts(
            task, record, ctx,
            cfg=cfg, all_tasks=all_tasks, records=records,
            run_index=run_index, planning_doc=planning_doc,
            verify_places=verify_places, landing=resolved_landing, accounts=accounts,
            ask_ci=ask_ci, ask_base=ask_base, liveness=liveness, broken=broken,
            statuses=statuses, ci=ci, scanning=scanning,
            merge_wait_error=merge_wait_error, merge_wait_checked_at=merge_wait_checked_at,
            start_failed=start_failed, starting_since=starting_since,
            pilot_held=pilot_held, sensitive=sensitive, unpublished=unpublished,
            facts_cache=facts_cache if facts_cache is not None else {},
            task_extras=task_extras, at=now_at,
        )
    return domain_explain_task(facts, now_at)


def explain_changes(
    rows: list[dict[str, Any]],
    ctx: Context,
    *,
    at: str | None = None,
    run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
    planning_doc: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """`[{id, why}]` for changes that are neither done nor rejected, for `status`."""
    now_at = at or clock_now()
    run_index = run_index if run_index is not None else runs.by_subject(ctx.store.root)
    planning_doc = planning_doc if planning_doc is not None else planning.read(ctx.store.root)
    rows_by_change: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        rows_by_change.setdefault(str(row["change"]), []).append(row)
    out: list[dict[str, Any]] = []
    for change_id, folder in design_model.change_folders(ctx.changes_dir):
        if (folder / "rejection.json").exists():
            continue
        own = rows_by_change.get(change_id, [])
        if own and all(r["state"] == "done" for r in own):
            continue
        path = folder / "design.md"
        text = design_model.normalize(path.read_text(encoding="utf-8")) if path.exists() else None
        is_current = bool(text is not None and design_model.is_current(folder))
        approval = design_model.approval_of(folder)
        if text is None:
            phase = "in_design"
        elif not is_current:
            phase = "awaiting_approval"
        elif any(r["state"] not in ("pending", "ready") for r in own):
            phase = "in_development"
        else:
            phase = "approved"
        critique = (design.critique_status(change_id, ctx.store.root, text)
                    if text and phase == "awaiting_approval" else None)
        critique_running = bool(critique and critique.get("status") == "running")
        blockers_count = len((critique or {}).get("blockers") or [])
        designer_run = _change_designer(run_index, change_id, planning_doc, at=now_at)
        task_whys = tuple((str(r["id"]), r["why"]) for r in own if "why" in r)
        facts = ChangeFacts(
            id=change_id,
            phase=phase,
            reapproval=(phase == "awaiting_approval" and approval is not None),
            critique_running=critique_running,
            blockers_count=blockers_count,
            designer=designer_run,
            tasks=task_whys,
        )
        out.append({"id": change_id, "why": domain_explain_change(facts, now_at)})
    return out


def _change_designer(
    run_index: Mapping[tuple[str, str], list[runs.Run]],
    change_id: str,
    planning_doc: Mapping[str, Any],
    *,
    at: str | None = None,
) -> RunFact | None:
    """The last designer run of the change or of the idea it came from."""
    designers = planning_doc.get("designers")
    found = designers.get(change_id) if isinstance(designers, Mapping) else None
    idea_id = found.get("idea") if isinstance(found, Mapping) and isinstance(found.get("idea"), str) else None
    return _latest_designer(run_index, change_id, idea_id, at=at)


def _latest_designer(
    run_index: Mapping[tuple[str, str], list[runs.Run]],
    change_id: str,
    idea_id: str | None = None,
    *,
    at: str | None = None,
) -> RunFact | None:
    entries = list(run_index.get(("change", change_id), []))
    if idea_id:
        entries = list(run_index.get(("idea", idea_id), [])) + entries
    return _run_fact(next((r for r in reversed(entries) if r["role"] == "designer"), None), at=at)


def explain_change(
    change: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    ctx: Context,
    *,
    at: str | None = None,
    run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
    planning_doc: Mapping[str, Any] | None = None,
) -> Why:
    """Explain one change from its board row and task `why`s."""
    now_at = at or clock_now()
    run_index = run_index if run_index is not None else runs.by_subject(ctx.store.root)
    planning_doc = planning_doc if planning_doc is not None else planning.read(ctx.store.root)
    change_id = str(change["id"])
    critique = change.get("critique") if isinstance(change.get("critique"), Mapping) else None
    rejection = change.get("rejection") if isinstance(change.get("rejection"), Mapping) else None
    own = [r for r in rows if r.get("change") == change_id and "why" in r]
    facts = ChangeFacts(
        id=change_id,
        phase=str(change.get("phase") or "in_design"),
        rejected_reason=str(rejection.get("reason")) if rejection and rejection.get("reason") else None,
        reapproval=bool(change.get("reapproval")),
        critique_running=bool(critique and critique.get("status") == "running"),
        blockers_count=len((critique or {}).get("blockers") or []),
        designer=_change_designer(run_index, change_id, planning_doc, at=now_at),
        tasks=tuple((str(r["id"]), r["why"]) for r in own),
    )
    return domain_explain_change(facts, now_at)


def explain_idea(
    idea: Mapping[str, Any],
    ctx: Context,
    *,
    at: str | None = None,
    run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
) -> Why:
    """Explain one idea from its board row and designer run."""
    now_at = at or clock_now()
    run_index = run_index if run_index is not None else runs.by_subject(ctx.store.root)
    idea_id = str(idea.get("id") or "")
    designer = _run_fact(
        next((r for r in reversed(run_index.get(("idea", idea_id), [])) if r["role"] == "designer"), None),
        at=now_at,
    )
    facts = IdeaFacts(
        id=idea_id,
        state=str(idea.get("state") or "open"),
        designer=designer,
    )
    return domain_explain_idea(facts, now_at)
