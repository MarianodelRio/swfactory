"""Task status, cards and next-step projections."""

from __future__ import annotations

import contextvars
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from swfactory.adapters import git
from swfactory.app import sync, task_context
from swfactory.app import (
    why as app_why,
)
from swfactory.app.agents import limits
from swfactory.app.design import planning
from swfactory.app.pilot import pilot as app_pilot
from swfactory.app.review import reviewers
from swfactory.app.review import status as review_status
from swfactory.app.snapshot import RepoSnapshot, TaskExtras
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import cleanup as task_cleanup
from swfactory.app.task import merges as task_merges
from swfactory.app.task import publish as task_publish
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task import views as task_views
from swfactory.app.task_context import Context
from swfactory.core import file_policy
from swfactory.core.clock import now as clock_now
from swfactory.domain import card as domain_card
from swfactory.domain import design_parse, review_policy, task_states
from swfactory.domain import pilot as domain_pilot
from swfactory.store import designs, locks, runs
from swfactory.store import pilot as store_pilot
from swfactory.store.state import State

_review_status = review_status
REMOTE_WORKERS = 3  # `gh` calls at once


def _remote_checks(
    record: State, ctx: Context, ask_ci: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    ci = task_remote_checks.ci_status(record, ctx) if ask_ci else None
    scanning = task_remote_checks.code_scanning_status(record, ctx)
    return ci, scanning


def status(ctx: Context, full: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Summary, every task and change with its card, with liveness from Orca. Fetches and looks
    for merges, deploys and usage limits first, at most once a minute (`full`: looks always)."""
    synced = sync.refresh(ctx.main_checkout, ctx.store.root, ctx.base(), force=False)
    observe = sync.observation_due(ctx.store.root) or full
    if observe:
        synced += task_merges.record_merges(ctx) + task_remote_checks.record_deploys(ctx)
    with git.reading():
        return _status_read(ctx, observe, synced)


def _fetch_remote_checks(
    remote_due: list[tuple[str, State, bool]],
    ctx: Context,
) -> dict[str, tuple[dict[str, Any] | None, dict[str, Any] | None]]:
    if not remote_due:
        return {}
    if len(remote_due) == 1:
        tid, record, ask_ci = remote_due[0]
        return {tid: _remote_checks(record, ctx, ask_ci)}
    with ThreadPoolExecutor(max_workers=REMOTE_WORKERS) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, _remote_checks, record, ctx, ask_ci)
            for _, record, ask_ci in remote_due
        ]
        return {item[0]: future.result() for item, future in zip(remote_due, futures, strict=True)}


def _status_read(ctx: Context, observe: bool, synced: list[str]) -> tuple[dict[str, Any], list[str]]:
    all_tasks = task_catalog.catalog(ctx)
    cfg = task_context.task_config(ctx)
    rows: list[dict[str, Any]] = []
    run_index = runs.by_subject(ctx.store.root)
    planning_doc = planning.read(ctx.store.root)
    landing = locks.landing_holder(ctx.store.root)
    awaiting = awaiting_approval(ctx, cfg)

    places = locks.verify_places(ctx.store.root)
    records: dict[str, State | None] = {}
    accounts = ctx.accounts()
    now_at = clock_now()
    pilot_state = store_pilot.read(ctx.store.root)
    mode = "autopilot" if domain_pilot.automatic(pilot_state) else "copilot"
    prepared: list[tuple[dict[str, Any], State | None, str | None, bool | None, dict[str, Any]]] = []
    remote_due: list[tuple[str, State, bool]] = []
    for task in all_tasks.values():
        liveness, record = task_views.liveness_and_interrupt(task, ctx)
        if observe:
            record = limits.refresh(task["id"], ctx, run_index=run_index)
        records[task["id"]] = record
        broken = task_views.broken_link(record)
        row = task_row(task, record, liveness, broken, cfg, ctx, run_index=run_index, catalog=all_tasks)
        if record and row["state"] == "to_merge" and record.get("published_at"):
            pr = record.get("pull_request")
            ask_ci = bool(observe and pr and not pr.get("closed"))
            remote_due.append((task["id"], record, ask_ci))
        prepared.append((task, record, liveness, broken, row))
    repo = RepoSnapshot(cfg=cfg, catalog=all_tasks, records=records, run_index=run_index, planning_doc=planning_doc,
                        verify_places=places, landing=landing, accounts=accounts)

    remote_results = _fetch_remote_checks(remote_due, ctx)

    for task, record, liveness, broken, row in prepared:
        ci, scanning = remote_results.get(task["id"], (None, None))
        if ci is not None:
            row["ci"] = ci
        if scanning is not None:
            row["code_scanning"] = scanning
        if ci is not None and row["state"] == "to_merge" and record is not None:
            row["next_step"] = next_step(row, record, task, cfg, ctx, statuses=row["review_status"], ci=ci,
                                         run_index=run_index)
        if place := places.get(task["id"]):
            row["verify_lock"] = place
        row["why"] = app_why.explain_task(
            task, record, ctx,
            repo=repo, at=now_at, ask_ci=observe,
            extras=TaskExtras(liveness=liveness, broken=broken, statuses=row["review_status"], ci=ci,
                              scanning=scanning),
        )
        row["merge_requested"] = task["id"] in pilot_state["merge_requests"]
        engine_fixes = cfg["git"]["ci_fix"] != "off" and not (record and record.get("ci_fix"))
        row["card"] = domain_card.card(
            row["why"], mode, "task", merge_requested=row["merge_requested"],
            engine_fixes_ci=engine_fixes,
            lead_fixes_ci=task_cards.lead_fixes_ci(task["id"], record, row["why"]["code"],
                                                   run_index, engine_fixes))
        rows.append(row)

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    summary = {"awaiting_approval": awaiting, "tasks": counts}
    lingering = _lingering_agents(rows, run_index)
    changes = app_why.explain_changes(rows, ctx, at=now_at, run_index=run_index, planning_doc=planning_doc, cfg=cfg)
    changes = [{**change, "card": domain_card.card(change["why"], mode, "change")} for change in changes]
    pilot_summary = app_pilot.status_summary(ctx, rows, repo)
    return {
        "summary": summary,
        "tasks": rows,
        "changes": changes,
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
             cfg: dict[str, Any], ctx: Context, review_status: bool = True,
             run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
             catalog: Mapping[str, Mapping[str, Any]] | None = None,
             records: Mapping[str, State | None] | None = None) -> dict[str, Any]:
    """One task as `status` shows it, from its record and what Orca said about it. `review_status`
    False skips the review gates (git calls) for a task whose reviews no longer matter."""
    row = task_views.view(task, ctx, record=record, records=records)
    statuses = _review_status.gates(task, record, cfg, ctx, catalog=catalog) if record and review_status else None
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
        acceptance={"verified": task_cards.verified_count(record),
                    "deferred": task_cards.deferred_count(record),
                    "total": len(task["acceptance"])},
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
        next_step=next_step(row, record, task, cfg, ctx, statuses=statuses, run_index=run_index),
    )
    return row


def awaiting_approval(ctx: Context, cfg: dict[str, Any]) -> list[str]:
    """Changes whose design can be approved now."""
    waiting = []
    for change_id, folder in designs.change_folders(ctx.changes_dir):
        if (folder / "rejection.json").exists():
            continue
        meta = designs.read_change_meta(folder)
        if meta.text is None or meta.is_current:
            continue
        others = designs.known_tasks(ctx.changes_dir, exclude=change_id)
        if not design_parse.draft(meta.text, change_id, others, cfg["checks"])[1]:
            waiting.append(change_id)
    return waiting


def _lead_run(record: State | None, task_id: str, ctx: Context,
              index: dict[tuple[str, str], list[runs.Run]] | None) -> runs.Run | None:
    """The run of the current attempt's lead, from `index` (`runs.by_subject`) when the caller has one."""
    run_id = task_cards.last_attempt(record).get("run") if record else None
    if not run_id:
        return None
    if index is None:
        return runs.read(ctx.store.root, str(run_id))
    return next((r for r in index.get(("task", task_id), []) if r["id"] == run_id), None)


def next_step(
    row: dict[str, Any], record: State | None, task: dict[str, Any], cfg: dict[str, Any], ctx: Context,
    ask: bool = True, statuses: dict[str, str] | None = None, ci: dict[str, Any] | None = None,
    run_index: dict[tuple[str, str], list[runs.Run]] | None = None,
) -> str:
    state = row["state"]
    if state == "ready":
        return f"/factory-build {task['id']}"
    if state == "pending":
        return str(row["reason"])
    if state == "in_progress":
        lead = _lead_run(record, task["id"], ctx, run_index)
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
            lead = _lead_run(record, task["id"], ctx, run_index)
            if lead and runs.liveness(lead) == "alive" and lead.get("agent_state") == "working":
                return f"fix review findings, then swfactory task review {task['id']}"
            return f"the review found problems: swfactory task resume {task['id']}"
        return f"review: {statuses.get(review_policy.REVIEW, 'not required')}, then finish"
    if state == "blocked" and row["reason"] == task_states.USAGE_LIMIT:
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
            return f"merged: cleanup pending (swfactory task cleanup {task['id']})"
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


def compact_status(data: dict[str, Any]) -> dict[str, Any]:
    """Compact projection of `swfactory status`."""
    rows = []
    for row in data["tasks"]:
        kept = {key: row[key] for key in ("id", "state", "next_step")}
        if "verify_lock" in row:
            kept["verify_lock"] = row["verify_lock"]
        if row.get("unpublished"):
            kept["unpublished"] = True
        if row.get("merge_requested"):
            kept["merge_requested"] = True
        if scanning := row.get("code_scanning"):
            if scanning["count"]:
                kept["code_scanning"] = scanning
        if "why" in row and row["state"] != "done":
            kept["why"] = app_why.compact_why(row["why"])
        if "card" in row and row["state"] != "done":
            kept["card"] = app_why.compact_card(row["card"])
        rows.append(kept)
    changes = [{"id": c["id"], "why": app_why.compact_why(c["why"]), "card": app_why.compact_card(c["card"])}
               for c in (data.get("changes") or [])]
    return {
        "summary": data["summary"],
        "tasks": rows,
        **({"changes": changes} if "changes" in data else {}),
        **({"lingering_agents": data["lingering_agents"]} if data.get("lingering_agents") else {}),
        **({"pilot": data["pilot"]} if "pilot" in data else {}),
    }


def status_markdown(data: dict[str, Any]) -> str:
    """Human-readable markdown projection of `swfactory status`."""
    lines: list[str] = []
    if pilot := data.get("pilot"):
        mode = pilot.get("mode", "copilot")
        paused = " (paused)" if pilot.get("paused") else ""
        engine = pilot.get("engine") or {}
        err = engine.get("error")
        busy = mode == "autopilot" or pilot.get("merge_requests")
        stopped = " (engine stopped)" if busy and not engine.get("running") and not err else ""
        nxt = (pilot.get("next") or {}).get("text") or ""
        line = f"Pilot: {mode}{paused}{stopped} · {pilot.get('running', 0)}/{pilot.get('max_running', 2)} · next: {nxt}"
        if err:
            line += f" · error: {err}"
        lines.append(line)
    for c in data.get("changes") or []:
        why = c.get("why") or {}
        text = why.get("text") or ""
        nxt = why.get("next") or ""
        lines.append(f"{c['id']}: {text}" + (f" Next: {nxt}" if nxt and nxt != "Nothing." else ""))
    for row in data.get("tasks") or []:
        why = row.get("why") or {}
        text = why.get("text") or row.get("state") or ""
        nxt = why.get("next") or row.get("next_step") or ""
        suffix = f" Next: {nxt}" if nxt and nxt != "Nothing to do." else ""
        lines.append(f"{row['id']} [{row['state']}]: {text}{suffix}")
    for agent in data.get("lingering_agents") or []:
        lines.append(f"! {agent['task']}: its {agent['role']} agent is still open; close its terminal when you no "
                     "longer need it")
    return "\n".join(lines) if lines else "No tasks."
