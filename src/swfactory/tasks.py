"""Task lifecycle.

Raises FactoryError with these codes:
- invalid_transition (EXIT_PRECONDITION): the action is not allowed from the task's state.
- task_not_found (EXIT_PRECONDITION): no approved change has a task with that id.
- task_not_ready (EXIT_PRECONDITION): claim of a task that is not `ready` (the reason is given).
- approval_not_on_base (EXIT_PRECONDITION): the approval commit is not on the base branch.
- task_claimed (EXIT_CONFLICT): the task is already claimed (from swfactory.state).
- already_launched (EXIT_CONFLICT): the current attempt already has a lead agent, or a launch
  whose result is unknown.
- launch_unconfirmed (EXIT_UNAVAILABLE): Orca did not answer a launch; an agent may have started.
- task_not_started (EXIT_PRECONDITION): the task has no state yet (it was never claimed).
- approval_not_valid (EXIT_PRECONDITION): unblock while the change's approval is not valid.
- manual_evidence_stale (EXIT_PRECONDITION): a review while a `manual` AC's evidence is
  missing or stale; `details` lists the ids (from swfactory.reviews).
- review_invalid (EXIT_PRECONDITION): the reviewer JSON does not follow the reviewer JSON contract.
- agent_missing (EXIT_USAGE): `task launch` without `--agent` and without `agents.lead` in the config.
- review_agent_missing (EXIT_USAGE): a review without `--agent`, a recorded reviewer or lead.
- workspace_not_clean (EXIT_PRECONDITION): `task cleanup` of a workspace with uncommitted files, or `task update`
  with uncommitted changes (or a merge in progress).
- workspace_in_use (EXIT_PRECONDITION): `task cleanup` of a workspace where an agent (lead, reviewer, subagent)
  is still running; `details` lists them.
- archive_hook_failed (EXIT_PRECONDITION): `task cleanup` refused because the repo's archive hook failed.
- checks_missing (EXIT_PRECONDITION): `swfactory check` without any check configured.
- not_merged (EXIT_PRECONDITION): `task merged` for a task that is neither waiting to be merged nor done.
- session_alive (EXIT_PRECONDITION): `recover --confirm` while Orca says the agent is alive.
- workspace_missing (EXIT_PRECONDITION): `recover --confirm` or `task update` when the workspace no longer
  exists.
- feedback_missing (EXIT_USAGE): `task rework` without feedback.
- already_merged (EXIT_PRECONDITION): `task rework` of a task whose work was already merged.
Plus the codes of factory.orca (Orca unavailable, not local, ...) and factory.models (model_unknown, ...).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from swfactory import (
    activity,
    design,
    design_model,
    file_policy,
    git,
    limit_text,
    limits,
    locks,
    models,
    review_policy,
    review_status,
    reviewers,
    runs,
    sync,
    task_approvals,
    task_blocks,  # noqa: F401
    task_cards,
    task_catalog,
    task_claim,  # noqa: F401
    task_cleanup,
    task_context,
    task_evidence,
    task_launch,
    task_merges,
    task_recover,  # noqa: F401
    task_remote_checks,
    task_states,
    task_views,
)
from swfactory import memory as project_memory
from swfactory.output import FactoryError, mask_secrets
from swfactory.state import State
from swfactory.task_context import Context

_review_status = review_status


def list_tasks(ctx: Context, observe: bool = True) -> dict[str, Any]:
    """Without `observe`, only what is on disk: no git, `gh` or Orca."""
    if observe:
        task_merges.record_merges(ctx)
        task_remote_checks.record_deploys(ctx)
    all_tasks = task_catalog.catalog(ctx)
    return {"tasks": [task_views.view(task, ctx, ask=observe) for task in all_tasks.values()]}


def _brief_parts(task: dict[str, Any]) -> dict[str, Any]:
    """What the lead reads first: the task's brief and the design parts that concern it (see
    `design.task_sections`), masked; `design_path` has the rest. Nothing if the design file is gone."""
    path = Path(task["design_path"])
    sections = {}
    if path.is_file():
        found = design.task_sections(path.read_text(encoding="utf-8"), task)
        sections = {title: mask_secrets(body) for title, body in found.items()}
    return {"brief": mask_secrets(task["brief"]).strip() if task.get("brief") else None,
            "design_sections": sections, "design_path": task["design_path"]}


def show_task(task_id: str, ctx: Context) -> dict[str, Any]:
    task_merges.record_merges(ctx)
    task_remote_checks.record_deploys(ctx)
    task = task_catalog.find_task(task_id, ctx)
    limits.refresh(task_id, ctx)
    shown = task_views.view(task, ctx)
    shown.update(_verify_lock(task_id, ctx))
    definition = {k: v for k, v in task.items() if k not in ("change", "approved")}
    record = ctx.store.read_task(task_id)
    cfg = task_context.task_config(ctx)
    attempts = (record or {}).get("attempts") or []
    if attempts and attempts[-1].get("relaunched_after"):
        shown["previous_limit"] = attempts[-2].get("limit")
    try:
        mode, why = task_evidence.ci_mode(task, record, cfg, ctx)
    except FactoryError as exc:  # showing a task never fails for this
        mode, why = "local", f"sensitive categories cannot be checked: {exc.message}"
    judge = task_context.freshness_judge(task, record, cfg, ctx) if record else None
    owed_checks, owed_acceptance = task_evidence.deferred_to_ci(record, judge) if record else ([], [])
    return {**definition, **shown, **_brief_parts(task), "record": record, "behind": _behind(record, ctx),
            "setup": task_launch.setup_status(task_id, record, ctx) if record and record.get("workspace") else None,
            "models": _helper_models(attempts, cfg),
            "review_agent": reviewers.review_agent(record, cfg),
            "review_status": review_status.gates(task, record, cfg, ctx) if record else {},
            "review_integration": review_status.covers_whole_change(task, record, ctx),
            "freshness": (task_evidence.task_freshness(task, record, cfg, ctx)
                          if record and record["state"] in task_views.ACTIVE else None),
            "adr": project_memory.adr_settings(cfg["docs"]["adr"]), "language": cfg["language"]["artifacts"],
            "ci_checks": mode, **({"ci_checks_reason": why} if why else {}),
            **({"ci_owed": {"checks": owed_checks, "acceptance": owed_acceptance,
                            "summary": task_evidence.named_deferred(owed_checks, owed_acceptance)}}
               if owed_checks or owed_acceptance else {}),
            "sensitive": task_approvals.sensitive_shown(task_id, record, ctx),
            "unpublished": task_views.unpublished(task, record, cfg),
            **({"ci": task_remote_checks.ci_status(record, ctx)} if record and record.get("published_at") else {}),
            **({"code_scanning": scanning}
               if record and record.get("published_at")
               and (scanning := task_remote_checks.code_scanning_status(record, ctx)) else {})}


def brief_task(task_id: str, ctx: Context) -> dict[str, Any]:
    """`task show` without `--full`: what the lead needs to decide its next step, from the files.
    Nothing is observed or recorded. Only a claimed, unfinished task asks git (and Orca for the base
    branch), read-only, because whether its reviews and checks still cover the code depends on it."""
    task = task_catalog.find_task(task_id, ctx)
    record = ctx.store.read_task(task_id)
    stored: State = record or {}
    cfg = task_context.task_config(ctx)
    row = task_views.view(task, ctx, ask=False)
    state = row["state"]
    unfinished = state in task_views.ACTIVE
    statuses = review_status.gates(task, stored, cfg, ctx) if record and unfinished else {}
    pending = task_views.unverified(task, stored)
    workspace = stored.get("workspace")
    pull_request = stored.get("pull_request")
    data: dict[str, Any] = {
        "id": task_id, "title": task["title"], "state": state, "reason": row["reason"], "branch": row["branch"],
        "workspace_path": str(task_context.workspace_path(stored)) if workspace else None,
        "setup": task_launch.setup_status(task_id, stored, ctx) if workspace else None,
        "next_step": _next_step(row, record, task, cfg, ctx, ask=False, statuses=statuses),
        "acceptance": {"verified": len(task["acceptance"]) - len(pending), "total": len(task["acceptance"]),
                       "pending": pending},
        "review_status": statuses,
        "checks": _brief_checks(task, stored, cfg, ctx, unfinished),
        "pr": {"number": pull_request["number"], "url": pull_request.get("url"),
               "state": "merged" if stored.get("merged_at") else "closed" if pull_request.get("closed")
               else "open"} if pull_request else None,
        "last_checkpoint": stored.get("last_checkpoint"),
        **_brief_parts(task),
    }
    if task_views.unpublished(task, record, cfg):
        data["unpublished"] = True
    if record and unfinished:
        data["sensitive"] = task_approvals.sensitive_shown(task_id, record, ctx)
        data["models"] = _helper_models(stored.get("attempts") or [], cfg)
        data["behind"] = _behind(record, ctx)
        data["freshness"] = task_evidence.task_freshness(task, record, cfg, ctx)
    if unfinished and (rework_round := task_cards.open_rework(stored)):
        data["rework"] = rework_round
    if task_states.limited(record):
        data["limit"] = stored.get("limit")
    data.update(_verify_lock(task_id, ctx))
    return data


def _verify_lock(task_id: str, ctx: Context) -> dict[str, Any]:
    """`verify_lock` of a task whose verify runs or waits its turn; nothing otherwise."""
    place = locks.verify_places(ctx.store.root).get(task_id)
    return {"verify_lock": place} if place else {}


def _brief_checks(task: dict[str, Any], record: State, cfg: dict[str, Any], ctx: Context,
                  unfinished: bool) -> str | None:
    """`pass`, `fail`, `not_run` or `stale` (code was committed after they ran)."""
    checks = record.get("checks")
    if not checks:
        return None
    if unfinished and record.get("workspace") and checks.get("commit"):
        cwd = task_context.workspace_path(record)
        base = ctx.base() if cwd.is_dir() else None
        try:
            last = git.last_code_commit(base, cwd, cfg) if base else None
            if last and last != checks["commit"] and not git.is_ancestor(last, checks["commit"], cwd):
                return "stale"
            judge = task_context.freshness_judge(task, record, cfg, ctx)
            if judge and task_evidence.stale_checks_reason(record, judge):
                return "stale"  # code came in from the base after they ran
        except FactoryError:
            return "stale"  # the commit they ran on cannot be placed
    status = str(checks.get("status", "not_run"))
    return {"passed": "pass", "failed": "fail"}.get(status, status)


def _helper_models(attempts: list[dict[str, Any]], cfg: dict[str, Any]) -> dict[str, dict[str, str | None]]:
    """The advisor and worker of the lead's provider, so the lead need not read the config. A model
    the catalog refuses is shown as written: showing a task never fails for this."""
    agent = (attempts[-1].get("agent") if attempts else None) or cfg["agents"]["lead"]
    found: dict[str, dict[str, str | None]] = {}
    for role in ("advisor", "worker"):
        try:
            model, effort, _ = models.for_role(cfg, agent, role, Path.home())
        except FactoryError:
            table = cfg["models"][agent]
            model, effort = table.get(role) or None, table.get(f"{role}_effort") or None
        found[role] = {"model": model, "effort": effort}
    return found


def _behind(record: State | None, ctx: Context) -> int | None:
    """Base commits the task's branch lacks, as last fetched; None without a workspace to ask."""
    base = ctx.base()
    if base is None or not record or not record.get("workspace"):
        return None
    cwd = task_context.workspace_path(record)
    if not cwd.is_dir():
        return None
    try:
        return git.behind(base, cwd)
    except FactoryError:
        return None  # showing a task never fails for this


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
    awaiting = awaiting_approval(ctx)
    attention += [f"{change} is awaiting approval" for change in awaiting]

    places = locks.verify_places(ctx.store.root)
    for task in all_tasks.values():
        liveness, record = task_views.liveness_and_interrupt(task, ctx)
        if observe:
            record = limits.refresh(task["id"], ctx)
        row = task_row(task, record, liveness, task_views.broken_link(record), cfg, ctx)
        reviewing = record is not None and row["state"] == "in_review" and (
            row["review_status"].get("review") in ("running", "pending"))
        needing = (activity.task_needing(task["id"], record, ctx.store.root, run_index, reviewing)
                   if record and record["state"] in task_views.ACTIVE else None)
        if record and row["state"] == "to_merge" and record.get("published_at") and (
                scanning := task_remote_checks.code_scanning_status(record, ctx)):
            row["code_scanning"] = scanning
            if scanning["count"]:
                line = task_remote_checks.scanning_line(scanning, record["pull_request"]["number"])
                attention.append(f"{task['id']}: {line}")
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
    return {"summary": summary, "tasks": rows, "attention": attention, "lingering_agents": lingering}, synced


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
    checkpoint = (record or {}).get("last_checkpoint")
    row.update(
        agent=attempt.get("agent"),
        model=attempt.get("model"),
        reviewer=attempt.get("reviewer"),
        reviewer_model=attempt.get("reviewer_model"),
        review_agent=reviewers.review_agent(record, cfg),
        liveness=liveness,
        last_checkpoint=checkpoint,
        minutes_since_checkpoint=task_views.minutes_since((checkpoint or {}).get("at") or attempt.get("started_at")),
        acceptance={"verified": task_cards.verified_count(record), "total": len(task["acceptance"])},
        reviews=[{k: r[k] for k in ("type", "round", "verdict", "commit")} for r in (record or {}).get("reviews", [])],
        review_status=statuses or {},
        review_runs=(record or {}).get("review_runs", []),
        review_diagnosis=(record or {}).get("review_diagnosis"),
        finding_status=review_policy.findings(record or {}),
        memory_policy=file_policy.settings(cfg),
        pull_request=(record or {}).get("pull_request"),
        rework=(record or {}).get("rework") or [],
        broken_link=broken,
        limit=(record or {}).get("limit"),
        unpublished=task_views.unpublished(task, record, cfg),
        next_step=_next_step(row, record, task, cfg, ctx, statuses=statuses),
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
        notes.append(f"{task}: {limit_text.describe(row.get('limit'))}; resume it with swfactory task resume {task}")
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


def _next_step(
    row: dict[str, Any], record: State | None, task: dict[str, Any], cfg: dict[str, Any], ctx: Context,
    ask: bool = True, statuses: dict[str, str] | None = None,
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
        return f"review: {statuses.get(review_policy.REVIEW, 'not required')}, then finish"
    if state == "blocked" and row["reason"] == task_states.REASON:
        return (f"after the reset: swfactory task resume {task['id']} (or, with another account active in Orca, "
                "--relaunch)")
    if state == "blocked":
        return f"resolve '{row['reason']}', then swfactory task unblock {task['id']}"
    if state == "interrupted":
        return f"swfactory task recover {task['id']}"
    if state == "to_merge" and record:
        return _after_finish(record, task, ctx, ask)
    if state == "done":
        if task_cleanup.cleanup_pending(record, cfg):
            if cfg["git"]["cleanup"] == "always":
                return f"merged: cleanup pending (swfactory task cleanup {task['id']})"
            return f"merged: remove its workspace? (swfactory task cleanup {task['id']}, or --keep)"
        return f"nothing: merged into {task_views.base_name(ctx, ask)}"
    return "nothing"


def _after_finish(record: State, task: dict[str, Any], ctx: Context, ask: bool = True) -> str:
    """Next step of a finished task: publish it, then the person merges it (or its PR)."""
    base = task_views.base_name(ctx, ask)
    branch = record["workspace"]["branch"]
    pull_request = record.get("pull_request")
    if pull_request and pull_request.get("closed"):
        return (f"PR #{pull_request['number']} was closed without merging: reopen it, or tell the Factory "
                f"it is merged (swfactory task merged {task['id']})")
    if pull_request:
        return f"merge PR #{pull_request['number']} when ready (the person decides)"
    if record.get("published_at"):
        return f"{branch} is pushed: open its PR or merge it into {base} (the person decides)"
    return f"swfactory task publish {task['id']}"
