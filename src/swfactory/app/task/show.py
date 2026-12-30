"""Task listing and show/brief views.

Raises FactoryError with these codes:
- task_not_found (EXIT_PRECONDITION): no approved change has a task with that id.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.app import memory as project_memory
from swfactory.app import snapshot, task_context
from swfactory.app import (
    why as app_why,
)
from swfactory.app.agents import limits, models
from swfactory.app.review import reviewers
from swfactory.app.review import status as review_status
from swfactory.app.snapshot import TaskExtras
from swfactory.app.task import approvals as task_approvals
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import evidence as task_evidence
from swfactory.app.task import launch as task_launch
from swfactory.app.task import merges as task_merges
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task import status as task_status
from swfactory.app.task import views as task_views
from swfactory.app.task_context import Context
from swfactory.core.output import FactoryError, redact_secrets
from swfactory.domain import design_parse, task_states
from swfactory.store import locks, workspace_numbers
from swfactory.store.state import State, empty_state


def list_tasks(ctx: Context, observe: bool = True) -> dict[str, Any]:
    """Without `observe`, only what is on disk: no git, `gh` or Orca."""
    if observe:
        task_merges.record_merges(ctx)
        task_remote_checks.record_deploys(ctx)
    all_tasks = task_catalog.catalog(ctx)
    return {"tasks": [task_views.view(task, ctx, ask=observe) for task in all_tasks.values()]}


def _brief_parts(task: dict[str, Any]) -> dict[str, Any]:
    """What the lead reads first: the task's brief and the design parts that concern it (see
    `design_parse.task_sections`), masked; `design_path` has the rest. Nothing if the design file is gone."""
    path = Path(task["design_path"])
    sections = {}
    if path.is_file():
        found = design_parse.task_sections(path.read_text(encoding="utf-8"), task)
        sections = {title: redact_secrets(body) for title, body in found.items()}
    return {"brief": redact_secrets(task["brief"]).strip() if task.get("brief") else None,
            "design_sections": sections, "design_path": task["design_path"]}


def show_task(task_id: str, ctx: Context) -> dict[str, Any]:
    task_merges.record_merges(ctx)
    task_remote_checks.record_deploys(ctx)
    task = task_catalog.find_task(task_id, ctx)
    limits.refresh(task_id, ctx)
    with git.reading():
        shown = task_views.view(task, ctx)
        shown.update(_verify_lock(task_id, ctx))
        definition = {k: v for k, v in task.items() if k not in ("change", "approved")}
        record = ctx.store.read_task(task_id)
        cfg = task_context.task_config(ctx)
        attempts = (record.get("attempts") if record else None) or []
        if attempts and attempts[-1].get("relaunched_after"):
            shown["previous_limit"] = attempts[-2].get("limit")
        try:
            mode, why = task_evidence.ci_mode(task, record, cfg, ctx)
        except FactoryError as exc:  # showing a task never fails for this
            mode, why = "local", f"sensitive categories cannot be checked: {exc.message}"
        judge = task_context.freshness_judge(record, cfg, ctx) if record else None
        owed_checks, owed_acceptance = task_evidence.deferred_to_ci(record, judge) if record else ([], [])
        ws_env_info: dict[str, Any] | None = None
        if record and record.get("workspace"):
            ws_entry = workspace_numbers.lookup(ctx.store.root, task_context.workspace_path(record))
            if ws_entry is not None:
                ws_env_info = {"number": ws_entry["number"], "id": ws_entry["id"], "port_base": ws_entry["port_base"]}
        statuses = review_status.gates(task, record, cfg, ctx) if record else {}
        ci = (task_remote_checks.ci_status(record, ctx)
              if record and record.get("published_at") else None)
        scanning = (task_remote_checks.code_scanning_status(record, ctx)
                    if record and record.get("published_at") else None)
        why_data = app_why.explain_task(
            task, record, ctx, repo=snapshot.read(ctx, cfg=cfg), ask_ci=True,
            extras=TaskExtras(statuses=statuses, ci=ci, scanning=scanning),
        )
        return {**definition, **shown, **_brief_parts(task), "record": record, "behind": _behind(record, ctx),
                "setup": task_launch.setup_status(task_id, record, ctx) if record and record.get("workspace") else None,
                **({"workspace_env": ws_env_info} if ws_env_info is not None else {}),
                "models": _helper_models(attempts, cfg),
                "review_agent": reviewers.review_agent(record, cfg),
                "review_status": statuses,
                "review_integration": review_status.covers_whole_change(task, record, ctx),
                "freshness": (task_evidence.task_freshness(record, cfg, ctx)
                              if record and record["state"] in task_views.ACTIVE else None),
                "adr": project_memory.adr_settings(cfg["docs"]["adr"]), "language": cfg["language"]["artifacts"],
                "ci_checks": mode, **({"ci_checks_reason": why} if why else {}),
                **({"ci_owed": {"checks": owed_checks, "acceptance": owed_acceptance,
                                "summary": task_evidence.named_deferred(owed_checks, owed_acceptance)}}
                   if owed_checks or owed_acceptance else {}),
                "sensitive": task_approvals.sensitive_shown(record, ctx),
                "unpublished": task_views.unpublished(record),
                "why": why_data,
                **({"ci_fix": record["ci_fix"]} if record and record.get("ci_fix") else {}),
                **({"ci": ci} if record and record.get("published_at") else {}),
                **({"code_scanning": scanning} if scanning else {})}


def brief_task(task_id: str, ctx: Context) -> dict[str, Any]:
    """`task show` without `--full`: what the lead needs to decide its next step, from the files.
    Nothing is observed or recorded. Only a claimed, unfinished task asks git (and Orca for the base
    branch), read-only, because whether its reviews and checks still cover the code depends on it."""
    with git.reading():
        task = task_catalog.find_task(task_id, ctx)
        record = ctx.store.read_task(task_id)
        stored: State = record if record is not None else empty_state(task_id)
        cfg = task_context.task_config(ctx)
        row = task_views.view(task, ctx, ask=False)
        state = row["state"]
        unfinished = state in task_views.ACTIVE
        statuses = review_status.gates(task, stored, cfg, ctx) if record and unfinished else {}
        pending = task_views.unverified(task, stored)
        workspace = stored.get("workspace")
        pull_request = stored.get("pull_request")
        why_data = app_why.explain_task(
            task, record, ctx, repo=snapshot.read(ctx, cfg=cfg), ask_ci=False, ask_base=False,
            extras=TaskExtras(statuses=statuses),
        )
        data: dict[str, Any] = {
            "id": task_id, "title": task["title"], "state": state, "reason": row["reason"], "branch": row["branch"],
            "workspace_path": str(task_context.workspace_path(stored)) if workspace else None,
            "setup": task_launch.setup_status(task_id, stored, ctx) if workspace else None,
            "next_step": task_status.next_step(row, record, task, cfg, ctx, ask=False, statuses=statuses),
            "why": app_why.compact_why(why_data),
            "acceptance": {"verified": len(task["acceptance"]) - len(pending),
                           "deferred": task_cards.deferred_count(record),
                           "total": len(task["acceptance"]),
                           "pending": pending},
            "review_status": statuses,
            "checks": brief_checks(task, stored, cfg, ctx, unfinished),
            "pr": {"number": pull_request["number"], "url": pull_request.get("url"),
                   "state": "merged" if stored.get("merged_at") else "closed" if pull_request.get("closed")
                   else "open"} if pull_request else None,
            "last_checkpoint": stored.get("last_checkpoint"),
            **_brief_parts(task),
        }
        if task_views.unpublished(record):
            data["unpublished"] = True
        if record and unfinished:
            data["sensitive"] = task_approvals.sensitive_shown(record, ctx)
            data["models"] = _helper_models(stored.get("attempts") or [], cfg)
            data["behind"] = _behind(record, ctx)
            data["freshness"] = task_evidence.task_freshness(record, cfg, ctx)
        if unfinished and (rework_round := task_cards.open_rework(stored)):
            data["rework"] = rework_round
        if ci_fix := stored.get("ci_fix"):
            data["ci_fix"] = ci_fix
        if task_states.limited(record):
            data["limit"] = stored.get("limit")
        data.update(_verify_lock(task_id, ctx))
        return data


def _verify_lock(task_id: str, ctx: Context) -> dict[str, Any]:
    """`verify_lock` of a task whose verify runs or waits its turn; nothing otherwise."""
    place = locks.verify_places(ctx.store.root).get(task_id)
    return {"verify_lock": place} if place else {}


def brief_checks(task: dict[str, Any], record: State, cfg: dict[str, Any], ctx: Context,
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
            judge = task_context.freshness_judge(record, cfg, ctx)
            if judge and task_evidence.stale_checks_reason(record, judge):
                return "stale"  # code came in from the base after they ran
        except FactoryError:
            return "stale"  # the commit they ran on cannot be placed
    status = str(checks.get("status", "not_run"))
    return {"passed": "pass", "failed": "fail"}.get(status, status)


def _helper_models(attempts: Sequence[Mapping[str, Any]], cfg: dict[str, Any]) -> dict[str, dict[str, str | None]]:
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


def compact_list(data: dict[str, Any]) -> dict[str, Any]:
    """Compact projection of `swfactory task list`."""
    return {"tasks": [{key: task[key] for key in ("id", "title", "state")} for task in data["tasks"]]}
