"""Read-only review status, gates, whole-change coverage, and reviewer liveness."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from swfactory.adapters import git
from swfactory.adapters.names import NAMES
from swfactory.app import task_context
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task_context import Context
from swfactory.core import file_policy
from swfactory.core.output import FactoryError
from swfactory.domain import design_model, review_policy, task_states, verification
from swfactory.domain.records import ReviewReport, ReviewRun
from swfactory.domain.review_policy import REVIEW
from swfactory.store import runs
from swfactory.store.state import State, parse

STALL_SECONDS = 45  # a reviewer's agent idle or ended this long without a valid report: the review stalled
WAIT_MAX_SECONDS = review_policy.WAIT_MAX_SECONDS


def digest(task: dict[str, Any], ctx: Context) -> str:
    return design_model.digest((ctx.main_checkout / task["design"]).read_text(encoding="utf-8"))


def context_matches(run: ReviewRun, task: dict[str, Any], record: State,
                    cfg: dict[str, Any], ctx: Context) -> bool:
    """Whether what the run was reserved against (task, checks, policy, project memory) still holds."""
    try:
        current_plan = verification.digest(verification.plan(task, cfg["checks"]))
    except FactoryError:
        return False
    if (run["verification_digest"] != current_plan or run["policy_digest"] != file_policy.digest(cfg)
            or run["task_definition"] != design_model.definition(task)):
        return False
    cwd = task_context.workspace_path(record)
    base = ctx.base()
    # Memory that only came in from the base is not the task's change; one the branch edited, or a merge
    # resolved by hand, is.
    changed = (git.changed_by_branch_since(run["commit"], base, cwd) if base
               else git.run(["diff", "--name-only", run["commit"], "HEAD"], cwd).splitlines())
    return not any(file_policy.memory(p, cfg) for p in changed)


def other_tasks(task: dict[str, Any], ctx: Context,
                catalog: Mapping[str, Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    change, task_id = task.get("change"), task.get("id")
    if not change or not task_id:
        return []
    source = catalog if catalog is not None else task_catalog.catalog(ctx, sync=False)
    return [dict(t) for t in source.values() if t["change"] == change and t["id"] != task_id]


def is_integration(task: dict[str, Any], ctx: Context,
                   catalog: Mapping[str, Mapping[str, Any]] | None = None) -> bool:
    """Whether `task`'s review also covers the whole change: the change has 2 or more tasks and
    every other task is `done` (merged)."""
    others = other_tasks(task, ctx, catalog=catalog)
    return bool(others) and all((r := ctx.store.read_task(o["id"])) is not None and r.get("state") == "done"
                                for o in others)


def covers_whole_change(task: dict[str, Any], record: State | None, ctx: Context,
                        catalog: Mapping[str, Mapping[str, Any]] | None = None) -> bool:
    """Whether the task's latest review covered the whole change (or, before any review, will)."""
    if record:
        active_runs = review_runs_of(record)
        if active_runs:
            return bool(active_runs[-1].get("integration"))
        if record.get("state") in ("to_merge", "done"):
            return False
    return is_integration(task, ctx, catalog=catalog)


def missing_whole_change_review(task: dict[str, Any], record: State, ctx: Context,
                                catalog: Mapping[str, Mapping[str, Any]] | None = None) -> bool:
    """True when `task` is finishing with every other task of its multi-task change already
    `to_merge` or `done`, and no integration review covered the whole change (parallel last tasks)."""
    others = other_tasks(task, ctx, catalog=catalog)
    if not others:
        return False
    if not all((r := ctx.store.read_task(o["id"])) is not None and r.get("state") in ("to_merge", "done")
               for o in others):
        return False
    return not covers_whole_change(task, record, ctx, catalog=catalog)


def review_runs_of(record: State) -> list[ReviewRun]:
    """The review runs that count: not cancelled, and not of the two types of 3.x (history)."""
    review_runs: list[ReviewRun] = record.get("review_runs", [])
    return [r for r in review_runs if r["type"] == REVIEW and r["status"] != "cancelled"]


def needs_review(task: dict[str, Any], cfg: dict[str, Any], ctx: Context | None = None,
                 catalog: Mapping[str, Mapping[str, Any]] | None = None) -> bool:
    """The task's `review` field (true, or a non-empty list in older designs), with the config's
    `always` / `never` applied. The last task of a multi-task change always gets a review unless
    reviews are disabled (`mode = "never"`)."""
    mode = cfg["review"]["mode"]
    if mode == "never":
        return False
    if mode == "always" or bool(task.get("review")):
        return True
    return ctx is not None and is_integration(task, ctx, catalog=catalog)


def gates(task: dict[str, Any], record: State, cfg: dict[str, Any], ctx: Context,
          last_behavior: str | None = None,
          catalog: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, str]:
    """{"review": missing/running/failed/stale/passed/...}, or {} when the task needs none; shared by
    views and finish. `last_behavior` is `git.last_code_commit` when the caller already holds it."""
    runs = review_runs_of(record)
    if not runs and not needs_review(task, cfg, ctx, catalog=catalog):
        return {}
    cwd = task_context.workspace_path(record) if record.get("workspace") else None
    base = ctx.base() if cwd else None
    if cwd is None or base is None or not cwd.is_dir():
        return {REVIEW: "unknown"}
    if not runs:
        return {REVIEW: "missing"}
    run = runs[-1]
    report = review_report(record, run["id"])
    last_behavior = last_behavior or git.last_code_commit(base, cwd, cfg)
    judge = task_context.freshness_judge(record, cfg, ctx)
    if (run["design_digest"] != digest(task, ctx)
            or (last_behavior != run["commit"] and not git.is_ancestor(last_behavior, run["commit"], cwd))
            or (judge is not None and judge(run["commit"]).review != "keep")
            or not context_matches(run, task, record, cfg, ctx)):
        status = "stale"
    elif run["status"] != "completed":
        status = str(run["status"])
        stuck = reviewer_condition(ctx.store.root, run) if status in task_states.UNFINISHED_RUNS else None
        if stuck and stuck[0] == "stalled":
            status = "reviewer_ended"
    elif report is None or report.get("historical"):
        status = "stale" if report else "missing"
    elif report["verdict"] == "pass" and open_reviews(record):
        status = "failed"
    elif any(not (ctx.store.root / p).is_file() for p in run.get("evidence", []) if not p.startswith("git:")):
        status = "evidence_missing"
    else:
        status = "passed" if report["verdict"] == "pass" else "failed"
    return {REVIEW: status}


def review_report(state: State, run_id: str) -> ReviewReport | None:
    reports: list[ReviewReport] = state.get("reviews", [])
    return next((r for r in reports if r.get("run_id") == run_id), None)


def open_reviews(record: State) -> list[dict[str, Any]]:
    """The unresolved blocker and major findings."""
    return [{key: finding.get(key) for key in ("id", "problem", "file", "line")}
            for finding in review_policy.findings(record, REVIEW).values()
            if finding["severity"] in ("blocker", "major") and finding["status"] != "resolved"]


def age(stamp: str | None) -> float:
    """Seconds since `stamp` (long ago when there is none)."""
    return (datetime.now(UTC) - parse(stamp)).total_seconds() if stamp else float("inf")


def agent_record(root: Path, run: ReviewRun) -> runs.Run:
    return cast(runs.Run, runs.read(root, str(run["agent_run"])) or {})


def reviewer_condition(root: Path, run: ReviewRun) -> tuple[str, str] | None:
    """What stops a review that has no report: ("stalled", why) when its reviewer's agent has been idle or
    ended for STALL_SECONDS (a late report may still come, but nobody is working on it), ("waiting", what)
    when the agent waits for the person (a permission, a question); None otherwise."""
    agent = agent_record(root, run) if run.get("agent_run") else None
    if not agent:
        return None
    if agent.get("agent_state") == "error" and agent.get("error_kind") == "account":
        reason = agent.get("last_message") or agent.get("error") or "account error"
        name = NAMES.get(str(agent.get("provider")), "The reviewer")
        return "stalled", f"{name} cannot use your account: {reason}"
    if runs.liveness(agent) == "finished":
        if agent.get("end_reason") == "launch_failed":
            return "stalled", "the reviewer's window never opened"
        since, how = agent.get("ended_at") or agent.get("last_event_at"), "ended"
    elif agent.get("agent_state") == "waiting":
        return "waiting", "the reviewer waits for the person: answer its agent in its terminal"
    elif agent.get("agent_state") in ("idle", "error"):
        since, how = agent.get("last_event_at"), "has been idle"
    else:
        return None
    if age(since) < STALL_SECONDS:
        return None
    return "stalled", f"the reviewer's agent {how} for over {STALL_SECONDS} seconds without a valid report"
