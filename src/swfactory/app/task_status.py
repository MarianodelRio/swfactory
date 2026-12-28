"""Task status, attention notes, and next-step projections."""

from __future__ import annotations

from typing import Any

from swfactory.adapters import names
from swfactory.app import (
    activity,
    limits,
    planning,
    review_status,
    reviewers,
    sync,
    task_cards,
    task_catalog,
    task_cleanup,
    task_context,
    task_merges,
    task_publish,
    task_remote_checks,
    task_views,
)
from swfactory.app import (
    pilot as app_pilot,
)
from swfactory.app import (
    why as app_why,
)
from swfactory.app.task_context import Context
from swfactory.core import file_policy
from swfactory.core.clock import now as clock_now
from swfactory.domain import design_model, limit_text, review_policy, task_states
from swfactory.store import locks, runs
from swfactory.store import pilot as store_pilot
from swfactory.store.state import State

_review_status = review_status

STALE_MINUTES = 10


def status(ctx: Context, full: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Summary, every task and what needs attention, with liveness from Orca. Fetches and looks
    for merges, deploys and usage limits first, at most once a minute (`full`: looks always)."""
    synced = sync.refresh(ctx.main_checkout, ctx.store.root, ctx.base(), force=False)
    observe = sync.observation_due(ctx.store.root) or full
    if observe:
        synced += task_merges.record_merges(ctx) + task_remote_checks.record_deploys(ctx)
    all_tasks = task_catalog.catalog(ctx)
    cfg = task_context.task_config(ctx)
    rows: list[dict[str, Any]] = []
    attention: list[str] = []
    run_index = runs.by_subject(ctx.store.root)
    planning_doc = planning.read(ctx.store.root)
    landing = locks.landing_holder(ctx.store.root)
    awaiting = awaiting_approval(ctx)
    attention += [f"{change} is awaiting approval" for change in awaiting]

    places = locks.verify_places(ctx.store.root)
    records = {tid: ctx.store.read_task(tid) for tid in all_tasks}
    accounts = ctx.accounts()
    now_at = clock_now()
    merge_requests = store_pilot.read(ctx.store.root)["merge_requests"]
    for task in all_tasks.values():
        liveness, record = task_views.liveness_and_interrupt(task, ctx)
        if observe:
            record = limits.refresh(task["id"], ctx)
        records[task["id"]] = record
        broken = task_views.broken_link(record)
        row = task_row(task, record, liveness, broken, cfg, ctx)
        reviewing = record is not None and row["state"] in ("in_review", "to_merge") and (
            row["review_status"].get("review") in ("running", "pending"))
        needing = (activity.task_needing(task["id"], record, ctx.store.root, run_index, reviewing)
                   if record and record["state"] in task_views.ACTIVE else None)
        ci = None
        scanning = None
        if record and row["state"] == "to_merge" and record.get("published_at"):
            pr = record.get("pull_request")
            if observe and pr and not pr.get("closed"):
                ci = task_remote_checks.ci_status(record, ctx)
                if ci is not None:
                    row["ci"] = ci
            if scanning := task_remote_checks.code_scanning_status(record, ctx):
                row["code_scanning"] = scanning
                if scanning["count"]:
                    assert pr is not None
                    line = task_remote_checks.scanning_line(scanning, pr["number"])
                    attention.append(f"{task['id']}: {line}")
        if ci is not None and row["state"] == "to_merge" and record is not None:
            row["next_step"] = next_step(row, record, task, cfg, ctx, statuses=row["review_status"], ci=ci)
        if place := places.get(task["id"]):
            row["verify_lock"] = place
        row["needs_you"] = needing is not None
        row["needs_note"] = needing and (
            f"{task['id']} is waiting for you: answer its agent in its terminal" if needing["state"] == "waiting"
            else f"{task['id']} asks you: {needing.get('detail') or 'answer its agent in its terminal'}"
            if needing["state"] == "asking"
            else f"{task['id']}: its agent stopped at a usage limit" if needing["state"] == "limited"
            else f"{task['id']}: its setup hook failed: fix the cause and run swfactory task setup {task['id']}"
            if needing["state"] == "setup_failed"
            else f"{task['id']}: its agent failed: {needing.get('detail') or 'unknown error'}")
        row["why"] = app_why.explain_task(
            task, record, ctx,
            cfg=cfg, at=now_at, all_tasks=all_tasks, records=records,
            run_index=run_index, planning_doc=planning_doc, verify_places=places,
            landing=landing, accounts=accounts, ask_ci=observe, liveness=liveness, broken=broken,
            statuses=row["review_status"], ci=ci, scanning=scanning,
        )
        row["merge_requested"] = task["id"] in merge_requests
        rows.append(row)
        attention += _attention(row)

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    summary = {"awaiting_approval": awaiting, "tasks": counts}
    lingering = _lingering_agents(rows, run_index)
    if lingering:
        done = ", ".join(dict.fromkeys(agent["task"] for agent in lingering))
        attention.append(f"1 agent of finished tasks is still open ({done}): close its terminal when you no longer "
                         "need it" if len(lingering) == 1 else
                         f"{len(lingering)} agents of finished tasks are still open ({done}): close their terminals "
                         "when you no longer need them")
    changes = app_why.explain_changes(rows, ctx, at=now_at, run_index=run_index, planning_doc=planning_doc)
    pilot_summary = app_pilot.status_summary(
        ctx, rows, cfg, planning_doc,
        catalog=all_tasks, records=records, run_index=run_index,
        places=places, landing=landing, accounts=accounts,
    )
    return {
        "summary": summary,
        "tasks": rows,
        "changes": changes,
        "attention": attention,
        "lingering_agents": lingering,
        **({"pilot": pilot_summary} if pilot_summary is not None else {}),
    }, synced


def _lingering_agents(rows: list[dict[str, Any]], index: dict[tuple[str, str], list[runs.Run]]
                      ) -> list[dict[str, Any]]:
    """The agents still alive whose task is done (nothing stops them but the person)."""
    return [{"task": row["id"], "run": run["id"], "role": run["role"], "provider": run["provider"]}
            for row in rows if row["state"] == "done"
            for run in index.get(("task", row["id"]), []) if runs.liveness(run) == "alive"]


def task_row(task: dict[str, Any], record: State | None, liveness: str | None, broken: bool | None,
             cfg: dict[str, Any], ctx: Context, review_status: bool = True) -> dict[str, Any]:
    """One task as `status` shows it, from its record and what Orca said about it. `review_status`
    False skips the review gates (git calls) for a task whose reviews no longer matter."""
    row = task_views.view(task, ctx)
    statuses = _review_status.gates(task, record, cfg, ctx) if record and review_status else None
    attempt = task_cards.last_attempt(record)
    checkpoint = record.get("last_checkpoint") if record else None
    row.update(
        agent=attempt.get("agent"),
        model=attempt.get("model"),
        reviewer=attempt.get("reviewer"),
        reviewer_model=attempt.get("reviewer_model"),
        review_agent=reviewers.review_agent(record, cfg),
        liveness=liveness,
        last_checkpoint=checkpoint,
        minutes_since_checkpoint=task_views.minutes_since(
            (checkpoint.get("at") if checkpoint else None) or attempt.get("started_at")),
        acceptance={"verified": task_cards.verified_count(record), "total": len(task["acceptance"])},
        reviews=[{k: r[k] for k in ("type", "round", "verdict", "commit")}
                 for r in (record.get("reviews", []) if record else [])],
        review_status=statuses or {},
        review_runs=record.get("review_runs", []) if record else [],
        review_diagnosis=record.get("review_diagnosis") if record else None,
        finding_status=review_policy.findings(record) if record else {},
        memory_policy=file_policy.settings(cfg),
        pull_request=record.get("pull_request") if record else None,
        rework=(record.get("rework") if record else None) or [],
        broken_link=broken,
        limit=record.get("limit") if record else None,
        unpublished=task_views.unpublished(record),
        next_step=next_step(row, record, task, cfg, ctx, statuses=statuses),
    )
    return row


def awaiting_approval(ctx: Context) -> list[str]:
    waiting = []
    for change_id, folder in design_model.change_folders(ctx.changes_dir):
        if not (folder / "design.md").exists() or (folder / "rejection.json").exists():
            continue
        if not design_model.is_current(folder):
            waiting.append(change_id)
    return waiting


def _attention(row: dict[str, Any]) -> list[str]:
    task, state, reason = row["id"], row["state"], row["reason"]
    notes = []
    if state == "done" and row["next_step"].startswith("merged: remove its workspace"):
        notes.append(f"{task} is merged: remove its workspace and branch? (swfactory task cleanup {task})")
    if state == "blocked" and reason == task_states.REASON:
        summary = limit_text.describe(row.get("limit"), labels=names.NAMES)
        notes.append(f"{task}: {summary}; resume it with swfactory task resume {task}")
    elif state == "blocked":
        notes.append(f"{task} is blocked: {reason}")
    if state == "interrupted" and not row.get("needs_you"):
        notes.append(f"{task} is interrupted: recover it with /factory-status")
    if row.get("needs_you") and not (state == "blocked" and reason == task_states.REASON):  # that one says it already
        notes.append(row["needs_note"])
    if state == "pending" and reason and "merged into" in reason:
        notes.append(f"{task} is pending: {reason}")
    if state == "to_merge" and (row.get("pull_request") or {}).get("closed"):
        notes.append(f"{task}: its PR was closed without merging")
    if state == "in_progress" and (row["minutes_since_checkpoint"] or 0) > STALE_MINUTES:
        notes.append(f"{task}: no checkpoint for {row['minutes_since_checkpoint']} minutes (only a warning)")
    if row["broken_link"]:
        notes.append(f"{task} has a broken link: its workspace no longer exists")
    return notes


def next_step(
    row: dict[str, Any], record: State | None, task: dict[str, Any], cfg: dict[str, Any], ctx: Context,
    ask: bool = True, statuses: dict[str, str] | None = None, ci: dict[str, Any] | None = None,
) -> str:
    state = row["state"]
    if state == "ready":
        return f"/factory-build {task['id']}"
    if state == "pending":
        return str(row["reason"])
    if state == "in_progress":
        run_id = task_cards.last_attempt(record).get("run") if record else None
        lead = runs.read(ctx.store.root, str(run_id)) if run_id else None
        if lead and runs.liveness(lead) == "finished":
            return f"its lead agent ended: swfactory task resume {task['id']}, or recover it"
        return (task_cards.card_detail(record) or "") if record else ""
    if state == "in_review":
        if statuses is None:
            statuses = review_status.gates(task, record, cfg, ctx) if record else {}
        if statuses.get(review_policy.REVIEW) == "reviewer_ended":
            return ("the reviewer ended without a result: cancel that review (swfactory task review-cancel "
                    f"{task['id']} --review <id>) and request another")
        if statuses.get(review_policy.REVIEW) == "failed":
            run_id = task_cards.last_attempt(record).get("run") if record else None
            lead = runs.read(ctx.store.root, str(run_id)) if run_id else None
            if lead and runs.liveness(lead) == "alive" and lead.get("agent_state") == "working":
                return f"fix review findings, then swfactory task review {task['id']}"
            return f"the review found problems: swfactory task resume {task['id']}"
        return f"review: {statuses.get(review_policy.REVIEW, 'not required')}, then finish"
    if state == "blocked" and row["reason"] == task_states.REASON:
        return (f"after the reset: swfactory task resume {task['id']} (or, with another account active in Orca, "
                "--relaunch)")
    if state == "blocked" and row["reason"] in task_states.DESIGN_BLOCK_REASONS:
        return f"approve the design again (swfactory design approve {task['change']})"
    if state == "blocked":
        return f"resolve '{row['reason']}', then swfactory task unblock {task['id']}"
    if state == "interrupted":
        return f"swfactory task resume {task['id']}, or swfactory task recover {task['id']}"
    if state == "to_merge" and record:
        if statuses is None:
            statuses = review_status.gates(task, record, cfg, ctx)
        rev = statuses.get(review_policy.REVIEW)
        if rev in task_states.UNFINISHED_RUNS:
            return f"review of incoming code is running, then swfactory task publish {task['id']}"
        if rev == "reviewer_ended":
            return ("the reviewer ended without a result: cancel that review (swfactory task review-cancel "
                    f"{task['id']} --review <id>) and request another")
        if rev == "failed":
            return (f"the review of incoming code found issues: swfactory task rework {task['id']}, "
                    "or merge the PR yourself")
        return _after_finish(record, task, ctx, ask, ci=ci)
    if state == "done":
        if task_cleanup.cleanup_pending(record, cfg):
            if cfg["git"]["cleanup"] == "always":
                return f"merged: cleanup pending (swfactory task cleanup {task['id']})"
            return f"merged: remove its workspace? (swfactory task cleanup {task['id']}, or --keep)"
        return f"nothing: merged into {task_views.base_name(ctx, ask)}"
    return "nothing"


def _after_finish(record: State, task: dict[str, Any], ctx: Context, ask: bool = True,
                  ci: dict[str, Any] | None = None) -> str:
    """Next step of a finished task: publish it, then its PR is merged (who merges it depends on the mode)."""
    base = task_views.base_name(ctx, ask)
    ws = record["workspace"]
    assert ws is not None
    branch = ws["branch"]
    pull_request = record.get("pull_request")
    if pull_request and pull_request.get("closed"):
        return (f"PR #{pull_request['number']} was closed without merging: reopen it, or tell the Factory "
                f"it is merged (swfactory task merged {task['id']})")
    if pull_request:
        if ci and ci.get("status") == "failed":
            return f"PR #{pull_request['number']}: CI failed; swfactory task rework {task['id']}"
        if ci and ci.get("status") == "pending":
            return f"PR #{pull_request['number']}: CI is running; merge it when it passes"
        return task_publish.who_merges(task["id"], pull_request["number"], ctx)
    if record.get("published_at"):
        return f"{branch} is pushed: open its PR or merge it into {base} (the person decides)"
    return f"swfactory task publish {task['id']}"
