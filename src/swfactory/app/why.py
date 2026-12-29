"""Gather facts from swfactory state and explain tasks and changes via `domain.why`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

from swfactory.adapters import names
from swfactory.app import activity, snapshot, task_context
from swfactory.app.agents import limits
from swfactory.app.design import design, planning
from swfactory.app.review import status as review_status
from swfactory.app.snapshot import RepoSnapshot, TaskExtras
from swfactory.app.task import approvals as task_approvals
from swfactory.app.task import cards as task_cards
from swfactory.app.task import cleanup as task_cleanup
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task import views as task_views
from swfactory.app.task_context import Context
from swfactory.core.clock import now as clock_now
from swfactory.core.clock import parse_time
from swfactory.domain import design_model, design_parse, limit_text, review_policy, task_states
from swfactory.domain.card import Card
from swfactory.domain.design_model import ChangePhase
from swfactory.domain.records import IdeaState, MergeFailed
from swfactory.domain.why import TaskFacts
from swfactory.domain.why import explain_task as domain_explain_task
from swfactory.domain.why_base import RunFact, Why
from swfactory.domain.why_planning import ChangeFacts, IdeaFacts, designer_busy
from swfactory.domain.why_planning import explain_change as domain_explain_change
from swfactory.domain.why_planning import explain_idea as domain_explain_idea
from swfactory.store import designs, runs
from swfactory.store import pilot as store_pilot
from swfactory.store.state import State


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
    detail = activity.run_detail(run, state)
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
    run_index: dict[tuple[str, str], list[runs.Run]],
    *,
    at: str | None = None,
) -> tuple[RunFact | None, RunFact | None]:
    mine = run_index.get(("task", task_id), [])
    attempt = record["attempts"][-1]["id"] if record and record.get("attempts") else None
    lead = activity.lead_run(record, mine)
    reviewers = [r for r in mine if r["role"] == "reviewer"
                 and (r.get("attempt") == attempt or runs.liveness(r) == "alive")]
    reviewer = reviewers[-1] if reviewers else None
    return _run_fact(lead, at=at), _run_fact(reviewer, at=at)


def _merge_failed(record: State | None) -> MergeFailed | None:
    """Why the last merge of the finished work the task has now failed, if it did."""
    failed = record.get("merge_failed") if record else None
    commits = (record.get("commits") if record else None) or []
    return failed if failed and failed.get("commit") == (commits[-1] if commits else None) else None


def _with_holds(own: TaskExtras | None, parent: TaskExtras) -> TaskExtras | None:
    """A dependency's extras carrying the Pilot's holds its dependent was given: they are repository-wide, and a
    dependency explained without them would say "Ready to start" for a task the Pilot could not start."""
    if parent.pilot_held is None or (own is not None and own.pilot_held is not None):
        return own
    return replace(own, pilot_held=parent.pilot_held) if own is not None else TaskExtras(pilot_held=parent.pilot_held)


def _dependency_facts(
    task_id: str,
    state: str,
    depends_on: tuple[str, ...],
    ctx: Context,
    repo: RepoSnapshot,
    extras: TaskExtras,
    ask_base: bool,
    facts_cache: dict[str, TaskFacts] | None,
    task_extras: Mapping[str, TaskExtras] | None,
    at: str | None,
    visited: frozenset[str],
) -> tuple[dict[str, str], dict[str, TaskFacts], bool]:
    dep_states: dict[str, str] = {}
    dep_facts: dict[str, TaskFacts] = {}
    cycle_hit = False
    if state in ("pending", "ready") and depends_on:
        next_visited = visited | {task_id}
        for dep_id in depends_on:
            dep_rec = repo.records.get(dep_id)
            dep_task = repo.catalog.get(dep_id)
            dep_states[dep_id] = task_views.task_state(dep_task, dep_rec, repo.records) if dep_task else (
                str(dep_rec["state"]) if dep_rec else "pending")
            if dep_task and dep_states[dep_id] != "done":
                if dep_id in next_visited:
                    cycle_hit = True
                elif facts_cache is not None and dep_id in facts_cache:
                    dep_facts[dep_id] = facts_cache[dep_id]
                else:
                    dep_facts[dep_id] = build_task_facts(
                        dep_task, dep_rec, ctx, repo, extras=_with_holds((task_extras or {}).get(dep_id), extras),
                        ask_ci=False, ask_base=ask_base, _visited=next_visited,
                        facts_cache=facts_cache, task_extras=task_extras, at=at,
                    )
    return dep_states, dep_facts, cycle_hit


@dataclass(frozen=True)
class _LimitFields:
    limit_name: str | None = None
    limit_until: str | None = None
    limit_resets_at: str | None = None
    limit_seen_at: str | None = None
    limit_can_resume: bool | None = None


def _limit_fields(record: State | None, accounts: dict[str, Any] | None) -> _LimitFields:
    limit_data = record.get("limit") if record else None
    if not limit_data:
        return _LimitFields()
    provider = str(limit_data.get("provider") or "")
    limit_resets_at = limit_data.get("resets_at")
    return _LimitFields(
        limit_name=names.NAMES.get(provider, provider or "Agent"),
        limit_until=limit_text.format_reset_time(limit_resets_at),
        limit_resets_at=limit_resets_at,
        limit_seen_at=limit_data.get("seen_at"),
        limit_can_resume=limits.can_resume(record, accounts) if accounts is not None and record is not None else None,
    )


def _sensitive_fields(
    record: State | None,
    state: str,
    sensitive: Sequence[Mapping[str, Any]] | None,
    ctx: Context,
) -> tuple[str | None, str | None]:
    sensitive_waiting = None
    sensitive_expired = None
    if record is not None and state in task_views.ACTIVE and (sensitive is not None or record.get("workspace")):
        sens = sensitive if sensitive is not None else task_approvals.sensitive_shown(record, ctx)
        if record.get("approval_wait"):
            waiting_item = next((c for c in sens if c.get("state") != "approved"), None)
            if waiting_item:
                sensitive_waiting = str(waiting_item["category"])
        expired_item = next((c for c in sens if c.get("state") == "outdated"), None)
        if expired_item:
            sensitive_expired = str(expired_item["category"])
    return sensitive_waiting, sensitive_expired


@dataclass(frozen=True)
class _RemoteCheckFields:
    ci_checked: bool = False
    ci_state: str | None = None
    ci_error: str | None = None
    scanning_blocked_count: int = 0
    scanning_pending: bool = False


def _remote_check_fields(
    record: State | None,
    state: str,
    ci: Mapping[str, Any] | None,
    scanning: Mapping[str, Any] | None,
    ask_ci: bool,
    ctx: Context,
) -> _RemoteCheckFields:
    ci_checked = False
    ci_state = None
    ci_error = None
    scanning_blocked_count = 0
    scanning_pending = False
    if state == "to_merge" and record is not None:
        pr = record.get("pull_request")
        should_ask = bool(ask_ci and record.get("published_at") and pr and not pr.get("closed"))
        if ci is None and should_ask:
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
        if scanning is None and should_ask:
            scanning = task_remote_checks.code_scanning_status(record, ctx)
        if scanning is not None:
            if scanning.get("blocked"):
                scanning_blocked_count = int(scanning.get("count") or 0)
            if scanning.get("mode") == "block" and scanning.get("status") == "pending":
                scanning_pending = True
    return _RemoteCheckFields(
        ci_checked=ci_checked,
        ci_state=ci_state,
        ci_error=ci_error,
        scanning_blocked_count=scanning_blocked_count,
        scanning_pending=scanning_pending,
    )


def build_task_facts(
    task: Mapping[str, Any],
    record: State | None,
    ctx: Context,
    repo: RepoSnapshot,
    *,
    extras: TaskExtras | None = None,
    ask_ci: bool = False,
    ask_base: bool = True,
    facts_cache: dict[str, TaskFacts] | None = None,
    task_extras: Mapping[str, TaskExtras] | None = None,
    at: str | None = None,
    _visited: frozenset[str] = frozenset(),
) -> TaskFacts:
    task_id = str(task["id"])
    if facts_cache is not None and task_id in facts_cache:
        return facts_cache[task_id]
    extras = extras or (task_extras or {}).get(task_id) or TaskExtras()
    cfg, records, run_index, planning_doc = repo.cfg, repo.records, repo.run_index, repo.planning_doc
    accounts, landing = repo.accounts, repo.landing
    liveness, broken, statuses, sensitive = extras.liveness, extras.broken, extras.statuses, extras.sensitive
    state = task_views.task_state(task, record, records)
    depends_on = tuple(str(d) for d in (task.get("depends_on") or ()))
    dep_states, dep_facts, cycle_hit = _dependency_facts(
        task_id, state, depends_on, ctx, repo, extras, ask_base, facts_cache, task_extras, at, _visited,
    )

    entered_at = ctx.store.entered_at(task_id) if record is not None and state != "done" else None
    todo = set(planning_doc.get("todo") or [])
    lead_run, reviewer_run = _task_runs(task_id, record, run_index, at=at)
    if liveness is None and record is not None and state in task_states.WORKING:
        run_id = record["attempts"][-1].get("run") if record.get("attempts") else None
        liveness = (lead_run.liveness if lead_run is not None and lead_run.id == run_id
                    else runs.liveness_of(ctx.store.root, run_id))
    if broken is None and record is not None:
        broken = bool(task_views.broken_link(record))

    lim = _limit_fields(record, accounts)

    busy = False
    if state == "blocked" and record and record.get("blocked_reason") == task_states.DESIGN_CHANGE_REQUESTED:
        busy = designer_busy(_change_designer(run_index, str(task["change"]), planning_doc, at=at))

    sensitive_waiting, sensitive_expired = _sensitive_fields(record, state, sensitive, ctx)

    place = repo.verify_places.get(task_id) or {}
    pause_note = next(
        (n for n in (record.get("notes") or []) if not n.get("read") and n.get("pause")),
        None,
    ) if record else None

    if statuses is None and record is not None and state in (*task_states.WORKING, "to_merge"):
        statuses = review_status.gates(dict(task), record, cfg, ctx)
    rev_state = (statuses or {}).get(review_policy.REVIEW)
    # A lead that ended its turn while its review runs waits for the review: it neither finished nor asks.
    if rev_state in task_states.UNFINISHED_RUNS and lead_run is not None:
        new_state = activity.waiting_review_state(lead_run.role, lead_run.state)
        if new_state != lead_run.state:
            lead_run = replace(lead_run, state=new_state)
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

    remote = _remote_check_fields(record, state, extras.ci, extras.scanning, ask_ci, ctx)

    held = extras.pilot_held
    held_entry = held.get(task_id) if isinstance(held, Mapping) else None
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
        limit_name=lim.limit_name,
        limit_until=lim.limit_until,
        limit_resets_at=lim.limit_resets_at,
        limit_seen_at=lim.limit_seen_at,
        limit_can_resume=lim.limit_can_resume,
        liveness=liveness,
        lead_run=lead_run,
        reviewer_run=reviewer_run,
        start_failed_reason=extras.start_failed.get("reason") if extras.start_failed else None,
        start_failed_at=extras.start_failed.get("at") if extras.start_failed else None,
        pilot_held_action=str(held_entry["action"]) if held_entry and held_entry.get("action") else None,
        pilot_held_error=str(held_entry.get("error") or "") if held_entry else None,
        pilot_held_at=str(held_entry["at"]) if held_entry and held_entry.get("at") else None,
        pilot_held_code=str(held_entry["code"]) if held_entry and held_entry.get("code") else None,
        starting_since=extras.starting_since,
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
        unpublished=extras.unpublished if extras.unpublished is not None else task_views.unpublished(record),
        published_at=record.get("published_at") if record else None,
        base_branch=task_views.base_name(ctx, ask=ask_base),
        pr_number=pr.get("number") if pr else None,
        pr_closed=bool(pr.get("closed")) if pr else False,
        landing_since=landing.get("started_at") if landing and landing.get("task") == task_id else None,
        ci_checked=remote.ci_checked,
        ci_state=remote.ci_state,
        ci_error=remote.ci_error,
        scanning_blocked_count=remote.scanning_blocked_count,
        scanning_pending=remote.scanning_pending,
        merge_wait_error=extras.merge_wait_error,
        merge_wait_checked_at=extras.merge_wait_checked_at,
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
    repo: RepoSnapshot | None = None,
    extras: TaskExtras | None = None,
    at: str | None = None,
    ask_ci: bool = False,
    ask_base: bool = True,
    facts_cache: dict[str, TaskFacts] | None = None,
    task_extras: Mapping[str, TaskExtras] | None = None,
) -> Why:
    """Explain one task's current state. Without `repo` it reads the repository now."""
    repo = repo or snapshot.read(ctx)
    task_id = str(task["id"])
    extras = extras or (task_extras or {}).get(task_id) or TaskExtras()
    if extras.pilot_held is None:
        extras = replace(extras, pilot_held=store_pilot.read(ctx.store.root).get("held") or {})
    now_at = at or clock_now()
    if facts_cache is not None and task_id in facts_cache:
        facts = facts_cache[task_id]
    else:
        facts = build_task_facts(
            task, record, ctx, repo, extras=extras, ask_ci=ask_ci, ask_base=ask_base,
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
    cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """`[{id, why}]` for changes that are neither done nor rejected, for `status`."""
    now_at = at or clock_now()
    run_index = run_index if run_index is not None else runs.by_subject(ctx.store.root)
    planning_doc = planning_doc if planning_doc is not None else planning.read(ctx.store.root)
    rows_by_change: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        rows_by_change.setdefault(str(row["change"]), []).append(row)
    out: list[dict[str, Any]] = []
    for change_id, folder in designs.change_folders(ctx.changes_dir):
        if (folder / "rejection.json").exists():
            continue
        own = rows_by_change.get(change_id, [])
        if own and all(r["state"] == "done" for r in own):
            continue
        meta = designs.read_change_meta(folder)
        text = meta.text
        problems = 0
        if text is not None and not meta.is_current:
            checks = (cfg or task_context.task_config(ctx))["checks"]
            others = designs.known_tasks(ctx.changes_dir, exclude=change_id)
            problems = design_parse.draft(text, change_id, others, checks)[1]
        phase = design_model.change_phase(
            rejected=False, has_design=text is not None, approved=meta.is_current, problems=problems,
            task_states=[r["state"] for r in own])
        critique = (design.critique_status(change_id, ctx.store.root, text)
                    if text and phase == "awaiting_approval" else None)
        critique_running = bool(critique and critique.get("status") == "running")
        blockers_count = len((critique or {}).get("blockers") or [])
        designer_run = _change_designer(run_index, change_id, planning_doc, at=now_at)
        task_whys = tuple((str(r["id"]), r["why"]) for r in own if "why" in r)
        facts = ChangeFacts(
            id=change_id,
            phase=phase,
            reapproval=(phase == "awaiting_approval" and meta.approval is not None),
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
    return _run_fact(activity.designer_run(run_index, idea_id=idea_id, change_id=change_id), at=at)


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
        phase=cast(ChangePhase, str(change.get("phase") or "in_design")),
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
        state=cast(IdeaState, str(idea.get("state") or "open")),
        designer=designer,
    )
    return domain_explain_idea(facts, now_at)
