"""Durable review requests and direct, idempotent delivery by the reviewer.

TaskStore owns every write. A terminal is a launch receipt, never the result channel.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import resources
from itertools import takewhile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from swfactory import (
    agents,
    antigravity,
    config,
    design,
    design_model,
    file_policy,
    freshness,
    git,
    limits,
    models,
    orca,
    paths,
    proof,
    review_policy,
    runs,
    spawn,
    task_states,
    verification,
)
from swfactory.names import NAMES
from swfactory.output import EXIT_CONFLICT, EXIT_PRECONDITION, EXIT_USAGE, FactoryError, mask_secrets
from swfactory.review_policy import REVIEW
from swfactory.state import State, TaskStore, now, parse

if TYPE_CHECKING:
    from swfactory.tasks import Context

# Longer prompts break as a command-line argument (about 32 K on Windows).
PROMPT_LIMIT = 24 * 1024
# This many re-reviews of only the new change before the whole diff is reviewed again.
DELTA_MAX_CHAIN = 3
WAIT_MAX_SECONDS = 3600

LIMIT_SECONDS = 5.0  # how often a waiting `task wait` looks for a usage limit
STALL_SECONDS = 45  # a reviewer's agent idle or ended this long without a valid report: the review stalled
DELIVERY_VARIABLE = "SWFACTORY_DELIVERY_GRACE"  # seconds its launcher waits before it delivers or closes
DELIVERY_GRACE = 5.0


def resolve_reviewer(
    explicit: str | None = None,
    *,
    attempt: dict[str, Any] | None = None,
    previous: dict[str, Any] | None = None,
    cfg: dict[str, Any] | None = None,
    lead: str | None = None,
) -> tuple[str | None, str | None]:
    """Resolve the reviewer provider and where it came from (`config`, `chosen`, `previous`, `lead`, or None)."""
    configured = ((cfg or {}).get("agents") or {}).get("reviewer") or None
    if explicit:
        return explicit, ("config" if configured and explicit == configured else "chosen")
    if attempt and attempt.get("reviewer"):
        return str(attempt["reviewer"]), attempt.get("reviewer_source")
    if previous and previous.get("reviewer"):
        return str(previous["reviewer"]), "previous"
    if configured:
        return str(configured), "config"
    if lead:
        return str(lead), "lead"
    return None, None


def _why(agent: str | None, source: str | None, configured: str | None, *, at_review: bool = False) -> str | None:
    if not agent or not source:
        return None
    cfg_name = NAMES.get(configured, configured) if configured else None
    if source == "config":
        return "configured in [agents] reviewer"
    if source == "chosen":
        where = "chosen at review" if at_review else "chosen at launch"
        return f"{where}; config says {cfg_name}" if cfg_name and configured != agent else where
    if source == "previous":
        return (f"kept from previous attempt; config says {cfg_name}"
                if cfg_name and configured != agent else "kept from previous attempt")
    if source == "lead":
        return "same as lead; no [agents] reviewer configured"
    return None


def review_agent(record: State | None, cfg: dict[str, Any]) -> dict[str, Any]:
    """The reviewer agent that a task uses (or would use), where it came from, and a one-line why."""
    configured = ((cfg or {}).get("agents") or {}).get("reviewer") or None
    if record is None:
        if configured:
            return {"agent": configured, "source": "config", "config": configured,
                    "why": "configured in [agents] reviewer"}
        return {"agent": None, "source": None, "config": None, "why": None}

    attempts = record.get("attempts") or []
    attempt = attempts[-1] if attempts else {}
    attempt_id = attempt.get("id")
    runs_for_attempt = [r for r in record.get("review_runs") or [] if r.get("attempt") == attempt_id]
    latest_run = runs_for_attempt[-1] if runs_for_attempt else None

    if latest_run and latest_run.get("agent"):
        agent: str | None = str(latest_run["agent"])
        source: str | None = latest_run.get("agent_source")
        at_review = bool(attempt.get("reviewer") and agent != attempt.get("reviewer"))
    elif attempt.get("reviewer"):
        agent = str(attempt["reviewer"])
        source = attempt.get("reviewer_source")
        at_review = False
    else:
        agent, source = resolve_reviewer(None, cfg=cfg, lead=attempt.get("agent"))
        at_review = False
        if agent and len(attempts) > 1 and attempt.get("reviewer") is None:
            why = ("no reviewer on this attempt after recover; falls back to [agents] reviewer"
                   if source == "config" else
                   "no reviewer on this attempt after recover; falls back to lead")
            return {"agent": agent, "source": source, "config": configured, "why": why}

    return {"agent": agent, "source": source, "config": configured,
            "why": _why(agent, source, configured, at_review=at_review)}


def delivery_grace() -> float:
    try:
        return max(0.0, float(os.environ.get(DELIVERY_VARIABLE, DELIVERY_GRACE)))
    except ValueError:
        return DELIVERY_GRACE


def report_file(root: Path, run_id: str) -> Path:
    """Where the reviewer of a review saves its report: a folder every agent's sandbox can write (the one
    swfactory already passes to Antigravity), the same for all providers. Its launcher delivers it if the
    reviewer cannot run `review-complete`."""
    return antigravity.hooks_dir(root) / "reports" / f"{run_id}.json"


def digest(task: dict[str, Any], ctx: Context) -> str:
    return design_model.digest((ctx.main_checkout / task["design"]).read_text(encoding="utf-8"))


def context_matches(run: dict[str, Any], task: dict[str, Any], record: State,
                    cfg: dict[str, Any], ctx: Context) -> bool:
    """Whether what the run was reserved against (task, checks, policy, project memory) still holds."""
    from swfactory.tasks import workspace_path

    try:
        current_plan = verification.digest(verification.plan(task, cfg["checks"]))
    except FactoryError:
        return False
    if (run["verification_digest"] != current_plan or run["policy_digest"] != file_policy.digest(cfg)
            or run["task_definition"] != design_model.definition(task)):
        return False
    cwd = workspace_path(record)
    base = ctx.base()
    # Memory that only came in from the base is not the task's change; one the branch edited, or a merge
    # resolved by hand, is.
    changed = (git.changed_by_branch_since(run["commit"], base, cwd) if base
               else git.run(["diff", "--name-only", run["commit"], "HEAD"], cwd).splitlines())
    return not any(file_policy.memory(p, cfg) for p in changed)


def _other_tasks(task: dict[str, Any], ctx: Context) -> list[dict[str, Any]]:
    from swfactory import tasks

    change, task_id = task.get("change"), task.get("id")
    if not change or not task_id:
        return []
    return [t for t in tasks.catalog(ctx, sync=False).values() if t["change"] == change and t["id"] != task_id]


def is_integration(task: dict[str, Any], ctx: Context) -> bool:
    """Whether `task`'s review also covers the whole change: the change has 2 or more tasks and
    every other task is `done` (merged)."""
    others = _other_tasks(task, ctx)
    return bool(others) and all((ctx.store.read_task(o["id"]) or {}).get("state") == "done" for o in others)


def covers_whole_change(task: dict[str, Any], record: State | None, ctx: Context) -> bool:
    """Whether the task's latest review covered the whole change (or, before any review, will)."""
    if record:
        active_runs = _runs(record)
        if active_runs:
            return bool(active_runs[-1].get("integration"))
        if record.get("state") in ("to_merge", "done"):
            return False
    return is_integration(task, ctx)


def missing_whole_change_review(task: dict[str, Any], record: State, ctx: Context) -> bool:
    """True when `task` is finishing with every other task of its multi-task change already
    `to_merge` or `done`, and no integration review covered the whole change (parallel last tasks)."""
    others = _other_tasks(task, ctx)
    if not others:
        return False
    if not all((ctx.store.read_task(o["id"]) or {}).get("state") in ("to_merge", "done") for o in others):
        return False
    return not covers_whole_change(task, record, ctx)


def _runs(record: State) -> list[dict[str, Any]]:
    """The review runs that count: not cancelled, and not of the two types of 3.x (history)."""
    return [r for r in record.get("review_runs", []) if r["type"] == REVIEW and r["status"] != "cancelled"]


def gates(task: dict[str, Any], record: State, cfg: dict[str, Any], ctx: Context,
          last_behavior: str | None = None) -> dict[str, str]:
    """{"review": missing/running/failed/stale/passed/...}, or {} when the task needs none; shared by
    views and finish. `last_behavior` is `git.last_code_commit` when the caller already holds it."""
    from swfactory import tasks

    runs = _runs(record)
    if not runs and not tasks.needs_review(task, cfg, ctx):
        return {}
    cwd = tasks.workspace_path(record) if record.get("workspace") else None
    base = ctx.base() if cwd else None
    if cwd is None or base is None or not cwd.is_dir():
        return {REVIEW: "unknown"}
    if not runs:
        return {REVIEW: "missing"}
    run = runs[-1]
    report = _report(record, run["id"])
    last_behavior = last_behavior or git.last_code_commit(base, cwd, cfg)
    judge = tasks._judge(task, record, cfg, ctx)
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
    elif report["verdict"] == "pass" and _open(record):
        status = "failed"
    elif any(not (ctx.store.root / p).is_file() for p in run.get("evidence", []) if not p.startswith("git:")):
        status = "evidence_missing"
    else:
        status = "passed" if report["verdict"] == "pass" else "failed"
    return {REVIEW: status}


def _find(state: State, run_id: str) -> dict[str, Any]:
    for run in state.get("review_runs", []):
        if run["id"] == run_id:
            return dict(run)
    open_run = next((r["id"] for r in reversed(_runs(state)) if r["status"] in task_states.UNFINISHED_RUNS), None)
    raise FactoryError("review_not_found", f"review {run_id} is not recorded for this task", EXIT_PRECONDITION,
                       next=f"the open review of {state.get('task')} is {open_run}: use --review {open_run}"
                       if open_run else None)


def _report(state: State, run_id: str) -> dict[str, Any] | None:
    return next((r for r in state.get("reviews", []) if r.get("run_id") == run_id), None)


def _delta(run: dict[str, Any], record: State, cwd: Path,
           judge: Callable[[str], freshness.Decision] | None = None) -> dict[str, Any] | None:
    """What `run` can limit itself to: the change since the last completed review of the same design
    and base, or, when the base moved with code the task depends on (`freshness`), of the same design: the
    reviewer gets what came in. None means the whole diff."""
    completed = [r for r in _runs(record) if r["status"] == "completed"]
    if not completed or run.get("empty_diff"):
        return None
    previous = completed[-1]
    report = _report(record, previous["id"])
    chain = len(list(takewhile(lambda r: "delta" in r, reversed(completed))))
    if (report is None or report.get("historical") or previous.get("empty_diff") or chain >= DELTA_MAX_CHAIN
            or (run.get("integration") and not previous.get("integration"))
            or previous["design_digest"] != run["design_digest"]
            or previous["commit"] == run["commit"]
            or not git.is_ancestor(previous["commit"], run["commit"], cwd)):
        return None
    incoming: list[str] = []
    if previous["base_commit"] != run["base_commit"]:  # the base moved: only a review of what came in is allowed
        decision = judge(previous["commit"]) if judge else None
        if decision is None or decision.review != "repeat_incoming":
            return None
        incoming = decision.incoming
    if git.has_binary(previous["commit"], run["commit"], cwd):
        return None
    delta = {"from_run": previous["id"], "from_commit": previous["commit"]}
    return {**delta, "incoming": incoming} if incoming else delta


def _evidence_path(task_id: str, name: str, ctx: Context) -> Path:
    return ctx.store.root / "evidence" / task_id / name


def _write(path: Path, text: str) -> None:
    """Masked and in one step: a reader never finds half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    partial.write_text(mask_secrets(text), encoding="utf-8")
    os.replace(partial, path)


def _snapshot(task_id: str, text: str, ctx: Context) -> str:
    """Keep the approved design once per digest; return its path relative to the state dir."""
    name = f"design-{design_model.digest(text).removeprefix('sha256:')[:12]}.md"
    path = _evidence_path(task_id, name, ctx)
    if not path.is_file():
        _write(path, text)
    return path.relative_to(ctx.store.root).as_posix()


def _launch_prompt(task: dict[str, Any], run: dict[str, Any], previous: dict[str, Any] | None,
                   cwd: Path, ctx: Context) -> str:
    """The prompt to launch; one over PROMPT_LIMIT goes to a file and a pointer is launched."""
    prompt = mask_secrets(_prompt(task, run, previous, cwd, ctx))
    if len(prompt.encode("utf-8")) <= PROMPT_LIMIT:
        return prompt
    path = _evidence_path(task["id"], f"review-{run['id']}.md", ctx)
    _write(path, prompt)
    return (f"You are the reviewer of task {task['id']}, review {run['id']}, commit {run['commit']}.\n"
            f"Your full instructions are in {path.resolve()}. Read that whole file before doing anything else "
            "and follow it exactly: it holds your role, what to review and how to deliver your report.")


def _change(run: dict[str, Any], previous: dict[str, Any] | None, cwd: Path) -> str:
    commit, base = run["commit"], run["base_commit"]
    if run.get("empty_diff"):
        return ("The diff against the base is empty (the work is already on the base branch, or nothing was "
                "committed): review the tree at this commit against the requirements.")
    start = run["delta"]["from_commit"] if previous else base
    text = ""
    incoming = run.get("delta", {}).get("incoming") if previous else None
    if previous:
        text = (f"This is a delta review: review {run['delta']['from_run']} (verdict {previous['verdict']}) covered "
                f"commit {start}. Review the change since then and what it could break; a requirement it does "
                "not touch needs no new reading.\n")
    if incoming:
        text += ("The base branch moved since that review and brought in files the task depends on: "
                 f"{', '.join(incoming)}. They are part of this change (commits of the base, not the task's own "
                 "work): review what they could break in the task and what the task must now do differently.\n")
    text += (f"Changed (`git diff --stat {start}..{commit}`, without lockfiles and generated files):\n"
             f"{git.diff_stat(start, commit, cwd)}\n"
             f"Commits:\n{git.run(['log', '--reverse', '--oneline', f'{start}..{commit}'], cwd)}\n"
             f"Read the hunks one file at a time: `git diff {start}..{commit} -- <path>`.")
    if previous:
        text += f" The whole task, for context only: `git diff {base}..{commit} -- <path>`."
    return text


def _requirements(run: dict[str, Any]) -> str:
    lines = []
    for key, text in run["requirements"].items():
        line = f"- {key}: {' '.join(text.split())}"
        if key.startswith("AC-"):
            line += (f" [{run['acceptance_status'].get(key, 'pending')}, evidence "
                     f"{run['acceptance_evidence'].get(key) or 'none'}]")
        lines.append(line)
    return "\n".join(lines)


def _integration_brief(task: dict[str, Any], run: dict[str, Any], cwd: Path, ctx: Context) -> str:
    """Whole-change scope and instructions, added to the prompt only for an integration review."""
    others = _other_tasks(task, ctx)
    task_lines = []
    for other in others:
        record = ctx.store.read_task(other["id"]) or {}
        files = git.commits_files(record.get("commits") or [], cwd)
        if files:
            listing = ", ".join(files)
        elif scope := other.get("scope"):
            listing = f"scope: {', '.join(scope)}"
        else:
            listing = "no files recorded"
        task_lines.append(f"- {other['id']} ({other['title']}): {listing}")
    snapshot_text = (ctx.store.root / run["design_snapshot"]).read_text(encoding="utf-8")
    other_acs = [f"- {key}: {' '.join(text.split())}"
                 for key, text in proof.all_acceptance_criteria(snapshot_text).items()
                 if key not in run["requirements"]]
    lines = [
        f"Whole-change review: {task['id']} is the last task of {task['change']} (all other tasks are done). "
        "Review this task's diff AND the whole change together. Read the earlier tasks' files at HEAD:",
        *task_lines,
    ]
    if other_acs:
        lines.append("Other change acceptance criteria (for whole-change review; do not add them to coverage):")
        lines.extend(other_acs)
    lines.append(
        "Check across the whole change: all change ACs and constraints, clauses split across tasks, "
        "the failure path to the user when a later or async step fails, data written by more than one task, "
        "one end-to-end trace across tasks, and operational files (scripts, runbooks) that list what was added. "
        "Report whole-change defects as ordinary findings (even outside this task's scope); "
        "`coverage` still covers only this task's Requirements above."
    )
    return "\n".join(lines)


def _prompt(task: dict[str, Any], run: dict[str, Any], previous: dict[str, Any] | None, cwd: Path,
            ctx: Context) -> str:
    from swfactory import tasks

    role = resources.files("swfactory").joinpath("templates/roles/reviewer.md").read_text(encoding="utf-8")
    role = role.partition("\n")[2]  # without the template mark
    parts = [
        role,
        f"Task {task['id']}: {task['title']}\nCommit {run['commit']}, base {run['base_commit']}.\n"
        f"Approved design: {(ctx.store.root / run['design_snapshot']).resolve()} "
        f"(read this snapshot, not {task['design']}, which may have changed).",
        _change(run, previous, cwd),
        f"Requirements (evidence paths are relative to {ctx.store.root.resolve()}):\n"
        f"{_requirements(run)}",
        "Other recorded evidence you may cite: "
        + ", ".join(p for p in run["evidence"] if p not in run["acceptance_evidence"].values()),
    ]
    if run.get("integration"):
        parts.append(_integration_brief(task, run, cwd, ctx))
    instructions = tasks._config(ctx)["review"].get("instructions", [])
    if instructions:
        parts.append("This repository's review instructions (read them in the checkout and apply them; a "
                     "violation is a finding of kind rule): " + ", ".join(instructions))
    if "deferred" in run["acceptance_status"].values():
        parts.append("A deferred criterion is left to the PR's CI and was not run here: judge the code and its "
                     "tests by reading them; being deferred is not a reason to fail.")
    open_findings = [f for f in run["previous_findings"].values() if f["status"] != "resolved"]
    if open_findings:
        parts.append("Open findings of earlier reviews; assess each blocker and major one in finding_status:\n"
                     + "\n".join(f"- {f['id']} ({f['severity']}) {f.get('file', '')}:{f.get('line', '')} "
                                 f"{' '.join(f['problem'].split())}" for f in open_findings))
    if run.get("agent") == "antigravity":
        parts.append(
            "Antigravity: run `swfactory` commands with `BypassSandbox: true`; "
            "read diffs one file at a time (`agy` cuts long output)."
        )
    where = report_file(ctx.store.root, run["id"]).resolve()
    parts.append(
        f"Report: save this JSON as {where}\n(or outside the repository if you cannot), then run\n"
        f"swfactory task review-complete {task['id']} --review {run['id']} --file <path> --json\n"
        "If that fails, end your turn: swfactory delivers the saved file.\n"
        f'{{"commit": "{run["commit"]}", "verdict": "pass|fail",\n'
        ' "findings": [{"severity": "blocker|major|minor", "kind": "quality|conformance|rule", "problem": "...", '
        '"file": "...", "line": 1, "fix": "..."}],\n'
        ' "coverage": {"AC-01": {"status": "satisfied|violated|unverified|not_applicable", '
        '"evidence": ["<reference above>"], "note": "..."}},\n'
        ' "finding_status": {"<earlier id>": {"status": "resolved|unresolved|partial|disputed", "reason": "..."}},\n'
        ' "diagnosis": "on a fail, why"}\n'
        "coverage has every requirement above and no other; a satisfied AC cites its own evidence. findings holds "
        "new ones only.")
    return "\n\n".join(p.strip() for p in parts) + "\n"


def _paused(task: dict[str, Any], record: State, delivered: list[dict[str, Any]],
            ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """The answer when a pause note stops the first review: nothing is reserved."""
    from swfactory import tasks

    data = {"task": task["id"], "state": record["state"], "notes": delivered, "paused": True}
    return data, tasks._card(task, record, ctx)


def _keep_notes(error: FactoryError, delivered: list[dict[str, Any]]) -> None:
    """A failed launch must not lose the notes just marked as read."""
    error.details = [*error.details, *(f"note from the person: {note['text']}" for note in delivered)]


def start(task_id: str, agent: str | None, ctx: Context, allow_empty_diff: bool = False,
          whole: bool = False) -> tuple[dict[str, Any], list[str]]:
    from swfactory import tasks

    task, record = tasks._started(task_id, ctx)
    if agent is not None and agent not in config.AGENT_NAMES:
        raise FactoryError("review_agent_unknown",
                           f"unknown review agent '{agent}'; use one of: {', '.join(config.AGENT_NAMES)}", EXIT_USAGE)
    if record["state"] not in ("in_progress", "in_review"):
        task_states.reject(record, "review", f"it is {record['state']}")
    cfg = tasks._config(ctx)
    delivered: list[dict[str, Any]] = []
    if record["state"] == "in_progress" and any(n.get("pause") and not n["read"] for n in record["notes"]):

        def pause(state: State) -> State:
            return task_states.deliver_notes(state, delivered) if state["state"] == "in_progress" else state

        return _paused(task, ctx.store.update_task(task_id, pause, "submit"), delivered, ctx)
    if not task["approved"]:
        raise proof.invalid("approve the current design before requesting a review")
    attempt = record["attempts"][-1]
    agent, agent_source = resolve_reviewer(agent, attempt=attempt, cfg=cfg, lead=attempt.get("agent"))
    if not agent:
        raise FactoryError("review_agent_missing", "name the reviewer with --agent", EXIT_USAGE)
    # Always the reviewer's model, never the lead's.
    model, effort, warnings = models.for_role(cfg, str(agent), "reviewer", Path.home(), tasks.orca_in_use(ctx))
    if not any(r["status"] in task_states.UNFINISHED_RUNS for r in _runs(record)):  # reusing one launches nothing
        limits.check_reviewer(str(agent), ctx)
    cwd = tasks.workspace_path(record)
    if not git.is_clean(cwd):
        raise FactoryError("workspace_not_clean", "commit tracked changes before starting a review", EXIT_PRECONDITION,
                           next=f"commit them, then swfactory task review {task_id}")
    base = ctx.base_or_raise()
    last_behavior = git.last_code_commit(base, cwd, cfg)
    judge = tasks._judge(task, record, cfg, ctx)
    text = (ctx.main_checkout / task["design"]).read_text(encoding="utf-8")
    parsed = design.parse_design(text, task["change"], design.known_tasks(ctx.changes_dir, task["change"]),
                                 cfg["checks"])
    definition = next((t for t in parsed["tasks"] if t["id"] == task_id), None)
    if definition != design_model.definition(task):
        raise proof.invalid("task definitions differ from the approved design; register and reapprove the change")
    required = proof.requirements(text, task)
    plan_digest = verification.digest(verification.plan(task, cfg["checks"]))
    unproven = tasks.check_problems(task, record, last_behavior, cwd, cfg, ctx)
    if unproven:
        raise FactoryError("verify_needed", f"verify {task_id} before a review: its checks do not prove the "
                           "current code", EXIT_PRECONDITION, unproven, next=f"swfactory task verify {task_id}")
    outdated = tasks.outdated_manual_evidence(task, record, last_behavior, cwd, ctx)
    if outdated:
        message = (f"manual evidence is stale or missing for {', '.join(outdated)}: renew it with task verify "
                   "--manual (--refresh --reason, or new --evidence) before the review")
        raise FactoryError("manual_evidence_stale", message, EXIT_PRECONDITION, outdated,
                           next=f"swfactory task verify {task_id} --manual <AC> --refresh --reason <why>")
    evidence = {p for p in (record.get("checks") or {}).get("evidence", {}).values()}
    evidence.update(e["evidence"] for e in record.get("acceptance", {}).values() if e.get("evidence"))
    evidence = {p for p in evidence if (ctx.store.root / p).is_file()}
    commit = git.run(["rev-parse", "HEAD"], cwd)
    base_commit = git.merge_base(base, cwd)
    empty_diff = not git.has_diff(base_commit, commit, cwd)
    if empty_diff and not allow_empty_diff:
        raise FactoryError("review_empty_diff",
                           f"nothing to review: the work of {task_id} is already on {base} (for example merged "
                           "outside the Factory) or its branch has no commits; to review the tree as it is, "
                           "use --allow-empty-diff", EXIT_PRECONDITION)
    snapshot = _snapshot(task_id, text, ctx)
    # A short id: the reviewer copies it into a command and a file name, and models mistype long ones.
    run = {"id": uuid.uuid4().hex[:8], "type": REVIEW, "agent": agent, "agent_source": agent_source,
           "model": model, "effort": effort, "attempt": attempt["id"], "commit": commit,
           "base_commit": base_commit, "design_digest": design_model.digest(text),
           "status": "reserved", "requested_at": now(), "agent_run": None,
           "design_snapshot": snapshot, "requirements": required,
           "task_definition": definition,
           "verification_digest": plan_digest, "policy_digest": file_policy.digest(cfg),
           "evidence": sorted(evidence),
           "acceptance_evidence": {key: value.get("evidence") for key, value in record["acceptance"].items()},
           "acceptance_status": {
               key: value.get("status") if tasks.covers_behavior(value, last_behavior, cwd, judge) else "stale"
               for key, value in record["acceptance"].items()},
           "previous_findings": review_policy.findings(record, REVIEW), "period": record.get("review_period", 0)}
    run["evidence"].append(f"git:{run['commit']}")
    if empty_diff:
        run["empty_diff"] = True
    if is_integration(task, ctx):
        run["integration"] = True
    delta = None if whole else _delta(run, record, cwd, judge)
    if delta:
        run["delta"] = delta
    selected: dict[str, Any] = {}

    def reserve(state: State) -> State:
        if state["state"] not in ("in_progress", "in_review"):
            task_states.reject(state, "review", "the task changed while reserving the review")
        if state["state"] == "in_progress":  # the first review hands over the notes and moves the task
            state = task_states.deliver_notes(state, delivered)
            if state["state"] == "blocked":
                return state
            state = task_states.transition(state, "submit")
        if (state.get("review_period", 0) != run["period"]
                or review_policy.findings(state, REVIEW) != run["previous_findings"]):
            raise proof.invalid("review context changed while reserving; request it again")
        active = [r for r in _runs(state) if r["status"] in task_states.UNFINISHED_RUNS]
        if active:
            previous = active[-1]
            if (previous["commit"] != run["commit"] or previous["design_digest"] != run["design_digest"]
                    or not context_matches(previous, task, state, cfg, ctx)):
                raise FactoryError("review_in_flight", "cancel the obsolete review before starting another",
                                   EXIT_CONFLICT)
            if whole and "delta" in previous:
                raise FactoryError("review_in_flight", f"review {previous['id']} is a delta already reserved; "
                                   "cancel it before reviewing the whole diff", EXIT_CONFLICT)
            if run.get("integration") and not previous.get("integration"):
                raise FactoryError("review_in_flight", f"review {previous['id']} did not cover the whole change; "
                                   "cancel it before starting an integration review", EXIT_CONFLICT)
            selected.update(previous)
        else:
            if delta and delta != _delta(run, state, cwd, judge):
                raise proof.invalid("review context changed while reserving; request it again")
            state.setdefault("review_runs", []).append(run)
            selected.update(run)
        return state

    reserved = ctx.store.update_task(task_id, reserve, "review_requested")
    if reserved["state"] == "blocked":
        return _paused(task, reserved, delivered, ctx)
    if record["state"] == "in_progress":
        warnings = warnings + tasks._card(task, reserved, ctx)
    since = selected.get("delta")
    prompt = _launch_prompt(task, selected, _report(reserved, since["from_run"]) if since else None, cwd, ctx)
    data = {"task": task_id, "agent": selected["agent"], "model": selected["model"],
            "review_id": selected["id"], "prompt": prompt, "launched": False, "run": selected,
            "notes": delivered, "paused": False,
            "next_step": f"swfactory task wait {task_id} --review {selected['id']} --timeout 1800 --json"}
    if since:
        data["delta"] = since
    if selected["id"] != run["id"]:
        return {**data, "reused": True}, warnings
    report_file(ctx.store.root, run["id"]).parent.mkdir(parents=True, exist_ok=True)
    try:
        where = tasks.opener(ctx)
    except FactoryError as exc:
        update_run(task_id, run["id"], {"status": "launch_failed", "error": exc.message}, ctx)
        _keep_notes(exc, delivered)
        raise
    subject = {"kind": "task", "id": task_id}
    mcp = cfg["agents"]["mcp"]
    if str(agent) == "claude" and isinstance(mcp, list):
        warnings += agents.mcp_config(mcp, cwd)[1]
    try:
        started = spawn.start(ctx.store.root, subject, "reviewer", str(agent), prompt, str(cwd),
                              f"{tasks._short_id(task_id)} · review", model, effort,
                              where, review_id=run["id"], attempt=attempt["id"],
                              setup=tasks.setup_for(task_id, record, ctx), mcp=mcp)
    except FactoryError as exc:
        # Only an Orca that did not answer leaves it unknown; a terminal that failed did not open.
        status = "launch_unknown" if isinstance(exc, orca.OrcaError) and exc.orca_code is None else "launch_failed"
        fields: dict[str, Any] = {"status": status, "error": exc.message}
        if status == "launch_unknown" and (found := spawn.find(ctx.store.root, subject, "reviewer",
                                                              review_id=run["id"])):
            fields["agent_run"] = found["id"]  # its launcher may still start
        update_run(task_id, run["id"], fields, ctx)
        _keep_notes(exc, delivered)
        raise
    receipt = {"agent_run": started["id"], **spawn.receipt(started)}
    update_run(task_id, run["id"], {"status": "running", "agent_run": started["id"]}, ctx)
    sent = _find(ctx.store.read_task(task_id) or {}, run["id"])
    return {**data, "launched": True, **receipt, "run": sent}, warnings


def update_run(task_id: str, run_id: str, fields: dict[str, Any], ctx: Context) -> None:
    _set(ctx.store, task_id, run_id, fields)


def _set(store: TaskStore, task_id: str, run_id: str, fields: dict[str, Any]) -> None:
    def apply(state: State) -> State:
        for run in state.get("review_runs", []):
            if run["id"] == run_id:
                # An agent may deliver before Orca returns its launch receipt.
                if run["status"] in ("completed", "cancelled"):
                    run.update({k: v for k, v in fields.items() if k != "status"})
                else:
                    run.update(fields)
        return state

    store.update_task(task_id, apply, "review_launch")


def complete(task_id: str, run_id: str, path: Path, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    from swfactory import tasks

    task, record = tasks._started(task_id, ctx)
    report = tasks._review_report(path)
    report = json.loads(mask_secrets(json.dumps(report)))
    run = _find(record, run_id)
    cwd = tasks.workspace_path(record)
    if run["type"] != REVIEW:
        raise FactoryError("review_invalid", f"review {run_id} was reserved by an earlier version: its result no "
                           "longer counts; cancel it and request a new one", EXIT_PRECONDITION,
                           next=f'swfactory task review-cancel {task_id} --review {run_id} --reason "old version"')
    if report["commit"] != run["commit"]:
        raise FactoryError("review_invalid", "the report's full commit must match the reserved review",
                           EXIT_PRECONDITION)
    rows = report.get("coverage")
    violated = isinstance(rows, dict) and any(isinstance(r, dict) and r.get("status") == "violated"
                                              for r in rows.values())
    if violated or any(f["severity"] in ("blocker", "major") for f in report["findings"]):
        report["verdict"] = "fail"
    proof.validate_coverage(report, run)
    saved: dict[str, Any] = {}

    def apply(state: State) -> State:
        active = next(r for r in state["review_runs"] if r["id"] == run_id)
        existing = next((r for r in state["reviews"] if r.get("run_id") == run_id), None)
        if existing:
            # Compare normalized input, before automatic ids and diagnosis defaults.
            if existing.get("submitted_report", {k: existing.get(k) for k in report}) != report:
                raise FactoryError("review_conflict", "this review already has a different result", EXIT_CONFLICT)
            saved.update(existing)
            return state
        newer = any(r["type"] == run["type"] and r["status"] != "cancelled"
                    for r in state["review_runs"][state["review_runs"].index(active) + 1:])
        current = (digest(task, ctx) == run["design_digest"] and cwd.is_dir()
                   and git.run(["rev-parse", "HEAD"], cwd) == run["commit"] and git.is_clean(cwd))
        # A task paused by a usage limit is still under review: another agent's report counts.
        phase = state.get("blocked_from") if task_states.limited(state) else state["state"]
        historical = (not current or newer or active["status"] == "cancelled" or phase != "in_review"
                      or run.get("period", 0) != state.get("review_period", 0)
                      or not context_matches(run, task, state, tasks._config(ctx), ctx))
        submitted = json.loads(json.dumps(report))
        # Historical reports are assessed against the context they actually saw.
        prepared = review_policy.prepare(json.loads(json.dumps(report)), run_id, state,
                                         run["previous_findings"] if historical else None)
        round_number = 1 + sum(r["type"] == run["type"] for r in state["reviews"])
        saved.update(**prepared, type=REVIEW, reviewer=run["agent"], round=round_number, run_id=run_id,
                     design_digest=run["design_digest"], historical=historical, at=now(),
                     period=run.get("period", 0), submitted_report=submitted)
        if active["status"] != "cancelled":
            active.update(status="completed", completed_at=now())
        return review_policy.append(state, saved, tasks._config(ctx))

    updated = ctx.store.update_task(task_id, apply, "review")
    return {"task": task_id, "state": updated["state"], "review": saved}, tasks._card(task, updated, ctx)


def wait(task_id: str, run_id: str | None, timeout: float, ctx: Context) -> dict[str, Any]:
    """Wait for a review result; without `run_id`, the newest unfinished one (the newest of all
    when none is: the reviewer may deliver before the lead asks)."""
    if not 0 <= timeout <= WAIT_MAX_SECONDS:
        raise FactoryError("review_invalid", f"wait timeout must be between 0 and {WAIT_MAX_SECONDS} seconds",
                           EXIT_USAGE)
    run_id = run_id or _newest(task_id, ctx)
    deadline = time.monotonic() + timeout
    look_at = 0.0
    waiting = None
    while True:
        record = ctx.store.read_task(task_id) or {}
        run = _find(record, run_id)
        report = _report(record, run_id)
        if not report and run["status"] in task_states.UNFINISHED_RUNS and time.monotonic() >= look_at:
            look_at = time.monotonic() + LIMIT_SECONDS
            stopped = limits.review_limited(task_id, run_id, ctx)
            if stopped:
                return {"task": task_id, "run": run, "review": None, "pending": False, "limited": stopped,
                        "next_step": limits.WAIT_NEXT.format(task=task_id)}
            condition = reviewer_condition(ctx.store.root, run)
            waiting = condition[1] if condition and condition[0] == "waiting" else None
            if condition and condition[0] == "stalled":
                if deliver(ctx.store.root, _agent_record(ctx.store.root, run)) in ("delivered", "over"):
                    continue  # its report was valid, or the review ended meanwhile: the next look finds it
                return {"task": task_id, "run": run, "review": None, "open": _open(record), "pending": False,
                        "stalled": condition[1], "next_step": _stalled_next(task_id, run, ctx)}
        if report or run["status"] in ("cancelled", "launch_failed") or time.monotonic() >= deadline:
            pending = not report and run["status"] not in ("cancelled", "launch_failed")
            data = {"task": task_id, "run": run, "review": report, "open": _open(record), "pending": pending}
            if pending:
                data["next_step"] = f"swfactory task wait {task_id} --review {run_id} --timeout 1800 --json"
                if waiting:
                    data["waiting_for_person"] = waiting
            return data
        time.sleep(min(0.2, max(0, deadline - time.monotonic())))


def _age(stamp: str | None) -> float:
    """Seconds since `stamp` (long ago when there is none)."""
    return (datetime.now(UTC) - parse(stamp)).total_seconds() if stamp else float("inf")


def _agent_record(root: Path, run: dict[str, Any]) -> runs.Run:
    return runs.read(root, str(run["agent_run"])) or {}


def reviewer_condition(root: Path, run: dict[str, Any]) -> tuple[str, str] | None:
    """What stops a review that has no report: ("stalled", why) when its reviewer's agent has been idle or
    ended for STALL_SECONDS (a late report may still come, but nobody is working on it), ("waiting", what)
    when the agent waits for the person (a permission, a question); None otherwise."""
    agent = _agent_record(root, run) if run.get("agent_run") else None
    if not agent:
        return None
    if agent.get("agent_state") == "error" and agent.get("error_kind") == "account":
        reason = agent.get("last_message") or agent.get("error") or "account error"
        name = NAMES.get(str(agent.get("provider")), "The reviewer")
        return "stalled", f"{name} cannot use your account: {reason}"
    if runs.liveness(agent) == "finished":
        since, how = agent.get("ended_at") or agent.get("last_event_at"), "ended"
    elif agent.get("agent_state") == "waiting":
        return "waiting", "the reviewer waits for the person: answer its agent in its terminal"
    elif agent.get("agent_state") in ("idle", "error"):
        since, how = agent.get("last_event_at"), "has been idle"
    else:
        return None
    if _age(since) < STALL_SECONDS:
        return None
    return "stalled", f"the reviewer's agent {how} for over {STALL_SECONDS} seconds without a valid report"


def _stalled_next(task_id: str, run: dict[str, Any], ctx: Context) -> str:
    """Cancel the stalled review and request another, with the repository's other agent when there is one."""
    attempt = (ctx.store.read_task(task_id) or {}).get("attempts", [{}])[-1]
    other = attempt.get("agent") if attempt.get("agent") not in (None, run["agent"]) else None
    again = f"swfactory task review {task_id}" + (f" --agent {other}" if other else "") + " --json"
    return (f'swfactory task review-cancel {task_id} --review {run["id"]} --reason "reviewer ended without a '
            f'result" --json, then {again}')


def deliver(root: Path, agent: runs.Run) -> str:
    """Complete the review of this reviewer's agent from the report file it saved, the same way
    `review-complete` does (masking, checks, idempotence). "delivered"; "none" (no file); "over" (the review
    is not open any more: completed or cancelled); "invalid" (the file is refused, and why is recorded in the
    review run; the same file is not read again). Never raises."""
    from swfactory import tasks

    task_id, run_id = (agent.get("subject") or {}).get("id"), agent.get("review_id")
    if agent.get("role") != "reviewer" or not task_id or not run_id:
        return "none"
    store = TaskStore(root)
    run = next((r for r in (store.read_task(task_id) or {}).get("review_runs", []) if r["id"] == run_id), None)
    if run is None or run["status"] in ("completed", "cancelled"):
        return "over"
    path = report_file(root, run_id)
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return "none"
    if (run.get("delivery") or {}).get("file") == stamp:
        return "invalid"
    try:
        complete(task_id, run_id, path, tasks.Context(paths.main_checkout(Path(agent["cwd"])), store))
    except (FactoryError, OSError, ValueError, KeyError) as exc:
        reason = exc.message if isinstance(exc, FactoryError) else f"{type(exc).__name__}: {exc}"
        with contextlib.suppress(FactoryError, OSError):
            _set(store, task_id, run_id, {"delivery": {"file": stamp, "error": mask_secrets(reason), "at": now()}})
        return "invalid"
    return "delivered"


def supervise(root: Path, agent: runs.Run, ended: bool = False) -> bool:
    """What the launcher of a reviewer's agent asks about every second (`ended`: the agent is gone): deliver
    the saved report once the agent has been idle for the grace, and say whether the review is over (recorded
    or cancelled, for the grace) so that the launcher closes the agent. Never raises."""
    grace = delivery_grace()
    task_id, run_id = (agent.get("subject") or {}).get("id"), agent.get("review_id")
    if agent.get("role") != "reviewer" or not task_id or not run_id:
        return False
    run = next((r for r in (TaskStore(root).read_task(task_id) or {}).get("review_runs", [])
                if r["id"] == run_id), None)
    if run is None:
        return False
    if run["status"] in ("completed", "cancelled"):
        return ended or _age(run.get("completed_at") or run.get("cancelled_at")) >= grace
    if ended or (agent.get("agent_state") == "idle" and _age(agent.get("last_event_at")) >= grace):
        return deliver(root, agent) == "delivered" and ended
    return False


def _newest(task_id: str, ctx: Context) -> str:
    from swfactory import tasks

    _, record = tasks._started(task_id, ctx)
    runs = _runs(record)
    if not runs:
        raise FactoryError("review_not_found", f"no review to wait for in {task_id}", EXIT_PRECONDITION,
                           next=f"swfactory task review {task_id}")
    unfinished = [r for r in runs if r["status"] in task_states.UNFINISHED_RUNS]
    return str((unfinished or runs)[-1]["id"])


def _open(record: State) -> list[dict[str, Any]]:
    """The unresolved blocker and major findings."""
    return [{key: finding.get(key) for key in ("id", "problem", "file", "line")}
            for finding in review_policy.findings(record, REVIEW).values()
            if finding["severity"] in ("blocker", "major") and finding["status"] != "resolved"]


def cancel(task_id: str, run_id: str, reason: str, ctx: Context) -> dict[str, Any]:
    if not reason.strip():
        raise FactoryError("review_invalid", "a cancellation reason is required", EXIT_PRECONDITION)

    def apply(state: State) -> State:
        _find(state, run_id)
        for run in state.get("review_runs", []):
            if run["id"] == run_id and run["status"] != "completed":
                run.update(status="cancelled", cancelled_at=now(), cancel_reason=reason)
        return state

    state = ctx.store.update_task(task_id, apply, "review_cancelled")
    run = _find(state, run_id)
    agent = runs.read(ctx.store.root, str(run["agent_run"])) if run.get("agent_run") else None
    # Its agent has nothing left to do; never the one running this command, nor a lead.
    if (run["status"] == "cancelled" and agent and agent["role"] == "reviewer"
            and os.environ.get(runs.RUN_VARIABLE) != agent["id"]):
        from swfactory import launcher

        launcher.stop(ctx.store.root, agent["id"])
    return {"task": task_id, "run": run}
