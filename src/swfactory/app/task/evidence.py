"""Task verification and manual-evidence freshness checks."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.app import task_context
from swfactory.app.review import status as review_status
from swfactory.app.task import approvals as task_approvals
from swfactory.app.task import freshness
from swfactory.app.task_context import Context
from swfactory.core import file_policy
from swfactory.core.output import FactoryError
from swfactory.domain import verification
from swfactory.store.state import State


def ci_kept_run(run: Mapping[str, Any]) -> bool:
    """Whether `run` is a `ci = true` check that passed locally or was deferred to CI."""
    return bool(run.get("ci")) and run.get("status") in ("passed", "ci")


def last_verify_passed(record: State) -> bool:
    """Whether the last verify passed on committed code: the checks, and every AC proven or left to CI."""
    checks: Mapping[str, Any] = record.get("checks") or {}
    return (checks.get("status") == "passed" and not checks.get("dirty")
            and all(ac.get("status") in ("verified", "deferred") for ac in record["acceptance"].values()))


def stale_checks_reason(record: State, judge: Callable[..., freshness.Decision]) -> str | None:
    """Why the recorded checks do not cover what came in from the base, or None when they still hold."""
    runs = [r for r in record.get("verification_runs") or [] if r.get("checks")]
    if runs:
        for run in runs:
            decision = judge(str(run["commit"]), ci=ci_kept_run(run))
            if decision.verify != "keep":
                return why_repeat(decision)
        return None
    checks: Mapping[str, Any] = record.get("checks") or {}
    decision = judge(str(checks["commit"]))
    return why_repeat(decision) if decision.verify != "keep" else None


def covers_behavior(entry: Mapping[str, Any], code_commit: str, cwd: Path,
                    judge: Callable[..., freshness.Decision] | None = None, *, ci: bool = False) -> bool:
    """Whether an AC's evidence was taken on committed code at or after the last behavioral change of the
    task, and (with `judge`) nothing that must be verified again came in from the base since."""
    commit = str(entry.get("commit") or "")
    return (bool(commit) and not entry.get("dirty")
            and (code_commit == commit or git.is_ancestor(code_commit, commit, cwd))
            and (judge is None or judge(commit, ci=ci).verify == "keep"))


def outdated_manual_evidence(task: dict[str, Any], record: State, code_commit: str, cwd: Path,
                             ctx: Context) -> list[str]:
    """The task's `manual` ACs whose evidence is missing or stale."""
    judge = task_context.freshness_judge(record, task_context.task_config(ctx), ctx)
    outdated = []
    for ac, how in task["acceptance"].items():
        entry = record["acceptance"].get(ac)
        if how == "manual" and not (entry and entry.get("status") == "verified"
                                    and evidence_exists(entry.get("evidence"), ctx)
                                    and covers_behavior(entry, code_commit, cwd, judge)):
            outdated.append(ac)
    return outdated


def policy_digest(cfg: dict[str, Any]) -> str:
    """Digest of file-policy settings and `[workspace.env]`, so changing either invalidates reused results."""
    base = file_policy.digest(cfg)
    ws_env = (cfg.get("workspace") or {}).get("env") or {}
    if not ws_env:
        return base
    payload = json.dumps({"policy": base, "workspace_env": ws_env}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def check_problems(task: dict[str, Any], record: State, code_commit: str, cwd: Path, cfg: dict[str, Any],
                   ctx: Context) -> list[str]:
    """Why the task's checks do not prove the current code; empty when they do. `finish` and every
    review require it."""
    problems: list[str] = []
    checks: Mapping[str, Any] = record.get("checks") or {}
    current_policy = policy_digest(cfg)
    if checks.get("policy_digest", current_policy) != current_policy:
        problems.append("memory/freshness policy changed: verify again")
    if not cfg["checks"]:
        problems.append("the repository has no project checks, and a task needs at least one: add it to [checks] in "
                        ".factory/config.toml (for example test = \"pytest\")")
    elif checks.get("status", "not_run") != "passed":
        problems.append(f"the project checks are {checks.get('status', 'not_run')}, not passed")
    elif checks.get("dirty"):
        problems.append("the project checks ran with uncommitted changes: commit them and verify again")
    elif checks["commit"] != code_commit and not git.is_ancestor(code_commit, checks["commit"], cwd):
        problems.append("the project checks passed on an older commit: run swfactory task verify again")
    elif ((judge := task_context.freshness_judge(record, cfg, ctx))
          and (stale_why := stale_checks_reason(record, judge))):
        problems.append("the project checks passed before code came in from the base "
                        f"({stale_why}): run swfactory task verify again")
    else:
        problems += [f"the evidence of the {name} check is missing: verify again"
                     for name, path in (checks.get("evidence") or {}).items() if not evidence_exists(path, ctx)]
    if checks.get("plan_digest"):
        try:
            current_plan = verification.digest(verification.plan(task, cfg["checks"]))
        except FactoryError as exc:
            problems.append(exc.message)
        else:
            if checks["plan_digest"] != current_plan:
                problems.append("verification commands or acceptance bindings changed: verify again")
    return problems


def why_repeat(decision: freshness.Decision) -> str:
    return "; ".join(decision.reasons[:3]) or ", ".join(decision.incoming[:3])


def evidence_exists(relative: str | None, ctx: Context) -> bool:
    return bool(relative) and (ctx.store.root / str(relative)).is_file()


def ci_mode(task: dict[str, Any], record: State | None, cfg: dict[str, Any], ctx: Context) -> tuple[str, str | None]:
    """Whether the task's `ci = true` checks are left to the PR's CI (`defer`) or must pass here too
    (`local`, with why): the repo's choice, the task's, or a sensitive category the branch touches."""
    if cfg["verify"]["ci_checks"] == "local":
        return "local", '[verify] ci_checks = "local" in the config'
    if task.get("ci_checks") == "local":
        return "local", "the task sets ci_checks: local"
    if cfg["approvals"]["categories"] and record and record.get("workspace"):
        cwd = task_context.workspace_path(record)
        if cwd.is_dir():
            base = ctx.base()
            if base is None:
                return "local", f"sensitive categories cannot be checked: {ctx.base_error()}"
            if touched := task_approvals.touched_categories(git.changed_files(base, cwd), base, cwd, cfg):
                return "local", f"the branch touches the sensitive category {', '.join(map(repr, touched))}"
    return "defer", None


def ci_kept_executions(record: State) -> set[str]:
    """Execution ids that have a passed or CI-deferred `ci = true` result."""
    return {str(r["id"]) for r in record.get("verification_runs", []) if ci_kept_run(r)}


def deferred_to_ci(record: State,
                   judge: Callable[..., freshness.Decision] | None = None) -> tuple[list[str], list[str]]:
    """The checks and ACs the PR's CI still owes: either left to CI (`ci`), or passed locally before
    an unrelated base update kept them under `[verify] after_update = "ci"`."""
    runs = []
    for run in record.get("verification_runs", []):
        if run["status"] == "ci":
            runs.append(run)
        elif (judge is not None and ci_kept_run(run) and run.get("commit")
              and judge(str(run["commit"]), ci=False).verify != "keep"
              and judge(str(run["commit"]), ci=True).verify == "keep"):
            runs.append(run)
    return [name for run in runs for name in run["checks"]], sorted(ac for run in runs for ac in run["acceptance"])


def deferred_quick_passed(record: State) -> bool:
    """True when at least one CI-deferred check ran and passed its `quick` command locally."""
    return any(run.get("status") == "ci" and isinstance(run.get("quick"), dict)
               and run["quick"].get("status") == "passed"
               for run in record.get("verification_runs", []))


def named_deferred(checks: list[str], acceptance: list[str]) -> str:
    return f"checks {', '.join(checks)}" + (f"; {', '.join(acceptance)}" if acceptance else "")


def task_freshness(record: State | None, cfg: dict[str, Any], ctx: Context,
                   fallback: str | None = None) -> dict[str, Any] | None:
    """What came in from the base since the oldest evidence the task has (a review, the checks, a verified
    AC), or since `fallback`, and what that makes it repeat: `Decision.as_json`. None without a workspace.
    Showing a task never fails for this."""
    judge = task_context.freshness_judge(record, cfg, ctx) if record else None
    if judge is None or record is None:
        return None
    cwd = task_context.workspace_path(record)
    try:
        commits = [str(r["commit"]) for r in review_status.review_runs_of(record)]
        sources: list[Mapping[str, Any]] = [*(record.get("acceptance") or {}).values()]
        if checks := record.get("checks"):
            sources.insert(0, checks)
        commits += [str(e["commit"]) for e in sources if e.get("commit")]
        unique_commits = list(dict.fromkeys(commits))
        oldest = next((c for c in unique_commits
                       if all(c == o or git.is_ancestor(c, o, cwd) for o in unique_commits)), None)
        since = oldest or fallback or git.merge_base(ctx.base_or_raise(), cwd)
        runs = record.get("verification_runs") or []
        ci_only = bool(runs) and all(ci_kept_run(r) for r in runs if r.get("commit") == since)
        return judge(since, ci=ci_only).as_json()
    except FactoryError:
        return None


def review_decision(record: State, cfg: dict[str, Any],
                    ctx: Context) -> freshness.Decision | None:
    """What came in from the base after the last review, when that makes the review stale."""
    runs = review_status.review_runs_of(record)
    judge = task_context.freshness_judge(record, cfg, ctx) if runs else None
    decision = judge(str(runs[-1]["commit"])) if judge else None
    return decision if decision and decision.review != "keep" else None
