"""Task finishing: closing gates, scope checks, and publishing the pull request.

Raises FactoryError with these codes:
- gates_not_met (EXIT_PRECONDITION): `finish` with closing criteria unmet; `details` lists them.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Callable
from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.app import task_context
from swfactory.app.review import status as review_status
from swfactory.app.task import approvals as task_approvals
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import evidence as task_evidence
from swfactory.app.task import execution as task_execution
from swfactory.app.task import freshness
from swfactory.app.task import publish as task_publish
from swfactory.app.task_context import Context
from swfactory.core import file_policy
from swfactory.core.output import EXIT_PRECONDITION, FactoryError, redact_secrets
from swfactory.domain import review_policy, task_states
from swfactory.store import pilot as store_pilot
from swfactory.store.state import State


def _closing_problems(
    task_id: str,
    task: dict[str, Any],
    record: State,
    memory: str,
    base: str,
    cwd: Path,
    cfg: dict[str, Any],
    code_commit: str,
    judge: Callable[..., freshness.Decision] | None,
    ctx: Context,
) -> tuple[list[str], list[str], list[str]]:
    problems: list[str] = []
    mode, why = task_evidence.ci_mode(task, record, cfg, ctx)
    left_checks, _ = task_evidence.deferred_to_ci(record)
    if mode == "local" and left_checks:
        problems.append(f"{', '.join(f'check:{name}' for name in left_checks)} was left to CI but must pass locally "
                        f"({why}): run swfactory task verify {task_id} again")
    ci_execs = task_evidence.ci_kept_executions(record)
    for ac in task["acceptance"]:
        entry = record["acceptance"].get(ac)
        status = entry.get("status", "pending") if entry else "pending"
        if status != "verified" and not (status == "deferred" and mode == "defer"):
            problems.append(f"{ac} is {status}, not verified")
        elif not entry or not task_evidence.evidence_exists(entry.get("evidence"), ctx):
            problems.append(f"the evidence of {ac} is missing: verify it again")
        elif not task_evidence.covers_behavior(entry, code_commit, cwd, judge,
                                               ci=entry.get("execution") in ci_execs):
            if task["acceptance"][ac] == "manual":
                problems.append(f"the manual evidence of {ac} is stale: it does not cover current committed "
                                "behavior; renew it with task verify --manual (--refresh --reason, or new "
                                "--evidence)")
            else:
                problems.append(f"the evidence of {ac} does not cover current committed behavior: verify it again")
    changed, untracked = git.uncommitted(cwd)
    if changed:
        problems.append(f"the workspace has uncommitted changes ({', '.join(changed[:5])}"
                        f"{', ...' if len(changed) > 5 else ''}): commit or discard them")
    problems += task_evidence.check_problems(task, record, code_commit, cwd, cfg, ctx)
    review_gate = review_status.gates(task, record, cfg, ctx, last_behavior=code_commit).get(review_policy.REVIEW,
                                                                                             "passed")
    if review_gate == "stale":
        problems.append("the review does not cover the last commit with code or current design"
                        + (f" or what came in from the base ({task_evidence.why_repeat(decision)})"
                           if (decision := task_evidence.review_decision(record, cfg, ctx)) else ""))
    elif review_gate != "passed":
        problems.append(f"the review has no current pass verdict ({review_gate})")
    if not memory.strip():
        problems.append("memory was not evaluated: pass --memory '<summary>' or --memory none")
    if not task["approved"]:
        problems.append(f"the approval of {task['change']} is no longer valid")
    changed_files = git.changed_files(base, cwd)
    problems += task_approvals.unapproved_categories(task_id, record, cwd, base, cfg)
    return problems, changed_files, untracked


def finish(task_id: str, memory: str, ctx: Context, summary: str = "") -> tuple[dict[str, Any], list[str]]:
    """Move the task to `to_merge` only if every closing criterion holds; it becomes `done` once
    its work is merged into the base branch."""
    task, _ = task_catalog.started_task(task_id, ctx)
    delivered: list[dict[str, Any]] = []

    def read_notes(state: State) -> State:
        """Like the first review, `finish` hands over unread notes first; a pause blocks the task."""
        task_states.require(state, task_states.WORKING, "finish")
        return task_states.deliver_notes(state, delivered)

    record = ctx.store.update_task(task_id, read_notes, "finish_notes")
    if record["state"] == "blocked":
        data = {"task": task_id, "state": "blocked", "notes": delivered, "paused": True,
                "message": "paused by the person before finishing: stop here"}
        return data, task_cards.card(task, record, ctx)
    base = ctx.base_or_raise()
    cwd = task_context.workspace_path(record)
    cfg = task_context.task_config(ctx)
    code_commit = git.last_code_commit(base, cwd, cfg)
    judge = task_context.freshness_judge(record, cfg, ctx)
    problems, changed_files, untracked = _closing_problems(
        task_id, task, record, memory, base, cwd, cfg, code_commit, judge, ctx,
    )
    if problems:
        raise FactoryError("gates_not_met", f"{task_id} cannot be done yet", EXIT_PRECONDITION, problems,
                           next=f"fix each item in details, then swfactory task finish {task_id} --memory <summary>")

    out_of_scope = _outside_scope(task, changed_files, cfg)
    commits = git.branch_commits(base, cwd)
    behind = git.behind(base, cwd)
    clean_summary = redact_secrets(summary.strip()) if summary and summary.strip() else ""

    def apply(state: State) -> State:
        state = task_states.transition(state, "finish")
        state["memory"] = memory
        if clean_summary:
            state["summary"] = clean_summary
        state["scope_warnings"] = out_of_scope
        state["commits"] = commits
        return state

    updated = ctx.store.update_task(task_id, apply, "finish")
    ctx.store.release_claim(task_id)
    warnings = [f"changed outside the task scope: {path}" for path in out_of_scope]
    owed_checks, owed_acceptance = task_evidence.deferred_to_ci(record, judge)
    if owed_checks:
        if task_evidence.deferred_quick_passed(updated):
            warnings.append(f"related tests passed locally; full suite in CI "
                            f"({task_evidence.named_deferred(owed_checks, owed_acceptance)}): do not merge on red")
        else:
            warnings.append(f"proven by the PR's CI, not run here "
                            f"({task_evidence.named_deferred(owed_checks, owed_acceptance)}): do not merge on red")
    warnings += task_execution.untracked_warning(untracked)
    unfixed = review_policy.open_findings(updated)
    for finding in unfixed:
        at = review_policy.where(finding)
        warnings.append(f"open finding {finding['id']} ({finding['severity']}{f', {at}' if at else ''}): "
                        f"{' '.join(finding['problem'].split())}")
    if behind:
        warnings.append(f"the base moved {behind} commit{'s' if behind != 1 else ''} since this branch: "
                        "run `swfactory task update` and verify again")
    if cfg["review"]["mode"] != "never" and review_status.missing_whole_change_review(task, updated, ctx):
        warnings.append("no review covered the whole change")
    warnings += task_cards.card(task, updated, ctx)
    published, next_step, more = _publish(task_id, updated, base, ctx)
    warnings += more
    data = {
        "task": task_id, "state": "to_merge", "memory": memory, "scope_warnings": out_of_scope,
        "notes": delivered, "open_findings": unfixed, "published": published, "next_step": next_step,
        "mode": store_pilot.read(ctx.store.root)["mode"],
    }
    if clean_summary:
        data["summary"] = clean_summary
    return data, warnings


def _publish(task_id: str, record: State, base: str,
             ctx: Context) -> tuple[dict[str, Any] | None, str, list[str]]:
    """Every finished task ends in a pull request. Answers what was published, what comes next and the
    warnings; a repository without `origin` is merged by the person, locally."""
    ws = record["workspace"]
    assert ws is not None
    if not git.has_remote("origin", ctx.main_checkout):
        return None, (f"there is no `origin` remote: the person merges {ws['branch']} into {base}; "
                      "it then shows as merged by itself"), []
    try:
        published, warnings = task_publish.publish(task_id, ctx)
    except FactoryError as exc:
        return None, f"swfactory task publish {task_id}", [f"finished, but publishing failed: {exc.message}"]
    if pull_request := published.get("pull_request"):
        return published, task_publish.who_merges(task_id, pull_request["number"], ctx), warnings
    return published, f"no pull request was opened: the person opens it against {base}", warnings


def _outside_scope(task: dict[str, Any], files: list[str], cfg: dict[str, Any]) -> list[str]:
    """Files outside the task's `scope` globs, ignoring `docs/` and `.factory/`."""
    scope = task.get("scope")
    if not scope:
        return []
    return [
        path for path in files
        if not path.startswith(".factory/") and not file_policy.memory(path, cfg)
        and not any(fnmatch.fnmatch(path, g) for g in scope)
    ]
