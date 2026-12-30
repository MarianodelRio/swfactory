"""Durable review requests and direct, idempotent delivery by the reviewer.

TaskStore owns every write. A terminal is a launch receipt, never the result channel.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from itertools import takewhile
from pathlib import Path
from typing import Any, cast

from swfactory.adapters import git
from swfactory.adapters.agents import commands as agents
from swfactory.app import task_context
from swfactory.app.agents import limits, models, run_control, spawn
from swfactory.app.review import reviewers
from swfactory.app.review import status as review_status
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import evidence as task_evidence
from swfactory.app.task import freshness
from swfactory.app.task_context import Context
from swfactory.core import file_policy
from swfactory.core.output import (
    EXIT_CONFLICT,
    EXIT_PRECONDITION,
    EXIT_USAGE,
    FactoryError,
    redact_secrets,
)
from swfactory.domain import design_model, proof, review_policy, task_states, verification
from swfactory.domain.design_parse import parse_design
from swfactory.domain.records import ReviewReport, ReviewRun, ReviewRunDelta, RunSubject
from swfactory.domain.review_policy import REVIEW
from swfactory.store import config, designs, paths, runs
from swfactory.store.state import State, TaskStore, empty_state, now

# Longer prompts break as a command-line argument (about 32 K on Windows).
PROMPT_LIMIT = 24 * 1024
# This many re-reviews of only the new change before the whole diff is reviewed again.
DELTA_MAX_CHAIN = 3
WAIT_MAX_SECONDS = review_status.WAIT_MAX_SECONDS

LIMIT_SECONDS = 5.0  # how often a waiting `task wait` looks for a usage limit
DELIVERY_VARIABLE = "SWFACTORY_DELIVERY_GRACE"  # seconds its launcher waits before it delivers or closes
DELIVERY_GRACE = 5.0
CLOSE_CEILING = 60.0  # seconds after completed_at before closing a reviewer that is still working


def delivery_grace() -> float:
    try:
        return max(0.0, float(os.environ.get(DELIVERY_VARIABLE, DELIVERY_GRACE)))
    except ValueError:
        return DELIVERY_GRACE


def report_file(root: Path, run_id: str) -> Path:
    """Where the reviewer of a review saves its report. Its launcher delivers it if the reviewer cannot run
    `review-complete`."""
    return paths.reports_dir(root) / f"{run_id}.json"


def _find(state: State, run_id: str) -> ReviewRun:
    runs_list: list[ReviewRun] = state.get("review_runs", [])
    for run in runs_list:
        if run["id"] == run_id:
            return cast(ReviewRun, dict(run))
    open_run = next((r["id"] for r in reversed(review_status.review_runs_of(state))
                     if r["status"] in task_states.UNFINISHED_RUNS), None)
    raise FactoryError("review_not_found", f"review {run_id} is not recorded for this task", EXIT_PRECONDITION,
                       next=f"the open review of {state.get('task')} is {open_run}: use --review {open_run}"
                       if open_run else None)


def _delta(run: ReviewRun, record: State, cwd: Path,
           judge: Callable[[str], freshness.Decision] | None = None) -> ReviewRunDelta | None:
    """What `run` can limit itself to: the change since the last completed review of the same design
    and base, or, when the base moved in files the task changed (`freshness`), of the same design: the
    reviewer gets what came in. None means the whole diff."""
    completed = [r for r in review_status.review_runs_of(record) if r["status"] == "completed"]
    if not completed or run.get("empty_diff"):
        return None
    previous = completed[-1]
    report = review_status.review_report(record, previous["id"])
    chain = len(list(takewhile(lambda r: "delta" in r, reversed(completed))))
    in_to_merge = record.get("state") == "to_merge"
    if (report is None or report.get("historical") or previous.get("empty_diff")
            or (not in_to_merge and chain >= DELTA_MAX_CHAIN)
            or (not in_to_merge and run.get("integration") and not previous.get("integration"))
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
    if not in_to_merge and git.has_binary(previous["commit"], run["commit"], cwd):
        return None
    delta: ReviewRunDelta = {"from_run": previous["id"], "from_commit": previous["commit"]}
    return {**delta, "incoming": incoming} if incoming else delta


def _evidence_path(task_id: str, name: str, ctx: Context) -> Path:
    return ctx.store.root / "evidence" / task_id / name


def _write(path: Path, text: str) -> None:
    """Masked and in one step: a reader never finds half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    partial.write_text(redact_secrets(text), encoding="utf-8")
    os.replace(partial, path)


def _snapshot(task_id: str, text: str, ctx: Context) -> str:
    """Keep the approved design once per digest; return its path relative to the state dir."""
    name = f"design-{design_model.digest(text).removeprefix('sha256:')[:12]}.md"
    path = _evidence_path(task_id, name, ctx)
    if not path.is_file():
        _write(path, text)
    return path.relative_to(ctx.store.root).as_posix()


def _launch_prompt(task: dict[str, Any], run: ReviewRun, previous: ReviewReport | None,
                   cwd: Path, ctx: Context) -> str:
    """The prompt to launch; one over PROMPT_LIMIT goes to a file and a pointer is launched."""
    prompt = redact_secrets(_prompt(task, run, previous, cwd, ctx))
    if len(prompt.encode("utf-8")) <= PROMPT_LIMIT:
        return prompt
    path = _evidence_path(task["id"], f"review-{run['id']}.md", ctx)
    _write(path, prompt)
    return (f"You are the reviewer of task {task['id']}, review {run['id']}, commit {run['commit']}.\n"
            f"Your full instructions are in {path.resolve()}. Read that whole file before doing anything else "
            "and follow it exactly: it holds your role, what to review and how to deliver your report.")


def _change(run: ReviewRun, previous: ReviewReport | None, cwd: Path) -> str:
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
        text += ("The base branch moved since that review and brought in changes to files this task changed: "
                 f"{', '.join(incoming)}. They are part of this change (commits of the base, not the task's own "
                 "work): review what they could break in the task and what the task must now do differently.\n")
    text += (f"Changed (`git diff --stat {start}..{commit}`, without lockfiles and generated files):\n"
             f"{git.diff_stat(start, commit, cwd)}\n"
             f"Commits:\n{git.run(['log', '--reverse', '--oneline', f'{start}..{commit}'], cwd)}\n"
             f"Read the hunks one file at a time: `git diff {start}..{commit} -- <path>`.")
    if previous:
        text += f" The whole task, for context only: `git diff {base}..{commit} -- <path>`."
    return text


def _requirements(run: ReviewRun) -> str:
    lines = []
    for key, text in run["requirements"].items():
        line = f"- {key}: {' '.join(text.split())}"
        if key.startswith("AC-"):
            line += (f" [{run['acceptance_status'].get(key, 'pending')}, evidence "
                     f"{run['acceptance_evidence'].get(key) or 'none'}]")
        lines.append(line)
    return "\n".join(lines)


def _integration_brief(task: dict[str, Any], run: ReviewRun, cwd: Path, ctx: Context) -> str:
    """Whole-change scope and instructions, added to the prompt only for an integration review."""
    others = review_status.other_tasks(task, ctx)
    task_lines = []
    for other in others:
        record = ctx.store.read_task(other["id"])
        files = git.commits_files((record.get("commits") if record else None) or [], cwd)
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


def _prompt(task: dict[str, Any], run: ReviewRun, previous: ReviewReport | None, cwd: Path,
            ctx: Context) -> str:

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
    instructions = task_context.task_config(ctx)["review"].get("instructions", [])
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
    parts.append(spawn.person_language_note(task_context.task_config(ctx)))
    if (agent_name := run.get("agent")) and (provider_note := agents.prompt_note(str(agent_name), "reviewer")):
        parts.append(provider_note)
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
    data = {"task": task["id"], "state": record["state"], "notes": delivered, "paused": True}
    return data, task_cards.card(task, record, ctx)


def _keep_notes(error: FactoryError, delivered: list[dict[str, Any]]) -> None:
    """A failed launch must not lose the notes just marked as read."""
    error.details = [*error.details, *(f"note from the person: {note['text']}" for note in delivered)]


@dataclass(frozen=True)
class _ValidatedStart:
    agent: str
    agent_source: str | None
    attempt: dict[str, Any]
    model: str | None
    effort: str | None
    warnings: list[str]
    last_behavior: str
    text: str
    definition: dict[str, Any]
    commit: str
    base_commit: str
    empty_diff: bool


def _validate_review_start(
    task_id: str, task: dict[str, Any], record: State, agent: str | None, cfg: dict[str, Any],
    cwd: Path, judge: Callable[..., freshness.Decision] | None, allow_empty_diff: bool, ctx: Context,
) -> _ValidatedStart:
    if not task["approved"]:
        raise proof.invalid("approve the current design before requesting a review")
    attempt = record["attempts"][-1]
    resolved_agent, agent_source = reviewers.resolve_reviewer(
        agent, attempt=attempt, cfg=cfg, lead=attempt.get("agent"))
    if not resolved_agent:
        raise FactoryError("review_agent_missing", "name the reviewer with --agent", EXIT_USAGE)
    all_runs = review_status.review_runs_of(record)
    has_active = any(r["status"] in task_states.UNFINISHED_RUNS for r in all_runs)
    if record["state"] == "to_merge" and not has_active:
        completed = [r for r in all_runs if r["status"] == "completed"]
        if (last_run := (completed[-1] if completed else None)) is None or (
                last_report := review_status.review_report(record, last_run["id"])) is None or (
                last_report.get("historical") or last_report["verdict"] != "pass"
                or not cwd.is_dir() or judge is None or judge(last_run["commit"]).review != "repeat_incoming"):
            task_states.reject(record, "review", "nothing new to review")
    # Always the reviewer's model, never the lead's.
    model, effort, warnings = models.for_role(cfg, str(resolved_agent), "reviewer", Path.home(),
                                              task_context.orca_in_use(ctx))
    if not has_active:  # reusing one launches nothing
        limits.check_reviewer(str(resolved_agent), ctx)
    if not git.is_clean(cwd):
        raise FactoryError("workspace_not_clean", "commit tracked changes before starting a review", EXIT_PRECONDITION,
                           next=f"commit them, then swfactory task review {task_id}")
    base = ctx.base_or_raise()
    last_behavior = git.last_code_commit(base, cwd, cfg)
    text = (ctx.main_checkout / task["design"]).read_text(encoding="utf-8")
    parsed = parse_design(text, task["change"], designs.known_tasks(ctx.changes_dir, task["change"]), cfg["checks"])
    definition = next((t for t in parsed["tasks"] if t["id"] == task_id), None)
    if definition != design_model.definition(task):
        raise proof.invalid("task definitions differ from the approved design; register and reapprove the change")
    if record["state"] != "to_merge":
        if unproven := task_evidence.check_problems(task, record, last_behavior, cwd, cfg, ctx):
            raise FactoryError("verify_needed", f"verify {task_id} before a review: its checks do not prove the "
                               "current code", EXIT_PRECONDITION, unproven, next=f"swfactory task verify {task_id}")
        if outdated := task_evidence.outdated_manual_evidence(task, record, last_behavior, cwd, ctx):
            message = (f"manual evidence is stale or missing for {', '.join(outdated)}: renew it with task verify "
                       "--manual (--refresh --reason, or new --evidence) before the review")
            raise FactoryError("manual_evidence_stale", message, EXIT_PRECONDITION, outdated,
                               next=f"swfactory task verify {task_id} --manual <AC> --refresh --reason <why>")
    commit, base_commit = git.run(["rev-parse", "HEAD"], cwd), git.merge_base(base, cwd)
    empty_diff = not git.has_diff(base_commit, commit, cwd)
    if empty_diff and not allow_empty_diff:
        raise FactoryError("review_empty_diff",
                           f"nothing to review: the work of {task_id} is already on {base} (for example merged "
                           "outside the Factory) or its branch has no commits; to review the tree as it is, "
                           "use --allow-empty-diff", EXIT_PRECONDITION)
    return _ValidatedStart(str(resolved_agent), agent_source, dict(attempt), model, effort, warnings,
                           last_behavior, text, cast(dict[str, Any], definition), commit, base_commit, empty_diff)


def _build_review_run(
    task_id: str, task: dict[str, Any], record: State, info: _ValidatedStart,
    cwd: Path, judge: Callable[..., freshness.Decision] | None, cfg: dict[str, Any], whole: bool, ctx: Context,
) -> ReviewRun:
    evidence = set((checks_rec.get("evidence") or {}).values()) if (checks_rec := record.get("checks")) else set()
    evidence.update(ev for e in record.get("acceptance", {}).values() if (ev := e.get("evidence")))
    evidence = {p for p in evidence if (ctx.store.root / p).is_file()}
    # A short id: the reviewer copies it into a command and a file name, and models mistype long ones.
    run: ReviewRun = {
        "id": uuid.uuid4().hex[:8], "type": REVIEW, "agent": info.agent, "agent_source": info.agent_source,
        "model": info.model, "effort": info.effort, "attempt": info.attempt["id"], "commit": info.commit,
        "base_commit": info.base_commit, "design_digest": design_model.digest(info.text),
        "status": "reserved", "requested_at": now(), "agent_run": None,
        "design_snapshot": _snapshot(task_id, info.text, ctx),
        "requirements": proof.requirements(info.text, task), "task_definition": info.definition,
        "verification_digest": verification.digest(verification.plan(task, cfg["checks"])),
        "policy_digest": file_policy.digest(cfg), "evidence": sorted(evidence) + [f"git:{info.commit}"],
        "acceptance_evidence": {key: value.get("evidence") for key, value in record["acceptance"].items()},
        "acceptance_status": {
            key: (value.get("status")
                  if record["state"] == "to_merge"
                  or task_evidence.covers_behavior(value, info.last_behavior, cwd, judge) else "stale")
            for key, value in record["acceptance"].items()},
        "previous_findings": review_policy.findings(record, REVIEW), "period": record.get("review_period", 0),
    }
    if info.empty_diff:
        run["empty_diff"] = True
    if record["state"] != "to_merge" and review_status.is_integration(task, ctx):
        run["integration"] = True
    if delta := (None if (whole and record["state"] != "to_merge") else _delta(run, record, cwd, judge)):
        run["delta"] = delta
    if record["state"] == "to_merge" and not (delta and delta.get("incoming")):
        # waiting to be merged, only what came in from the base is reviewed: never the whole task again
        task_states.reject(record, "review", "nothing new to review")
    return run


def _spawn_reviewer(
    task_id: str, record: State, run: ReviewRun, info: _ValidatedStart, prompt: str,
    cfg: dict[str, Any], cwd: Path, delivered: list[dict[str, Any]], ctx: Context,
) -> tuple[dict[str, Any], list[str]]:
    report_file(ctx.store.root, run["id"]).parent.mkdir(parents=True, exist_ok=True)
    try:
        where = task_context.opener(ctx)
    except FactoryError as exc:
        update_run(task_id, run["id"], {"status": "launch_failed", "error": exc.message}, ctx)
        _keep_notes(exc, delivered)
        raise
    subject: RunSubject = {"kind": "task", "id": task_id}
    mcp = cfg["agents"]["mcp"]
    warnings = agents.warnings(info.agent, mcp, cwd)
    try:
        spec = runs.RunSpec(subject, "reviewer", info.agent, prompt, str(cwd),
                            f"{task_context.short_id(task_id)} · review", info.model, info.effort,
                            review_id=run["id"], attempt=info.attempt["id"],
                            setup=task_context.setup_for(task_id, record, ctx), mcp=mcp)
        started = spawn.start(ctx.store.root, spec, where)
    except FactoryError as exc:
        # Only an opener that did not confirm leaves it unknown; one that failed did not open.
        status = "launch_unknown" if exc.unconfirmed else "launch_failed"
        fields: dict[str, Any] = {"status": status, "error": exc.message}
        if status == "launch_unknown" and (found := spawn.find(ctx.store.root, subject, "reviewer",
                                                              review_id=run["id"])):
            fields["agent_run"] = found["id"]  # its launcher may still start
        update_run(task_id, run["id"], fields, ctx)
        _keep_notes(exc, delivered)
        raise
    update_run(task_id, run["id"], {"status": "running", "agent_run": started["id"]}, ctx)
    return {"agent_run": started["id"], **spawn.receipt(started)}, warnings


def start(task_id: str, agent: str | None, ctx: Context, allow_empty_diff: bool = False,
          whole: bool = False) -> tuple[dict[str, Any], list[str]]:
    task, record = task_catalog.started_task(task_id, ctx)
    if agent is not None and agent not in config.AGENT_NAMES:
        raise FactoryError("review_agent_unknown",
                           f"unknown review agent '{agent}'; use one of: {', '.join(config.AGENT_NAMES)}", EXIT_USAGE)
    if record["state"] not in ("in_progress", "in_review", "to_merge"):
        task_states.reject(record, "review", f"it is {record['state']}")
    cfg = task_context.task_config(ctx)
    delivered: list[dict[str, Any]] = []
    if record["state"] == "in_progress" and any(n.get("pause") and not n["read"] for n in record["notes"]):
        return _paused(task, ctx.store.update_task(
            task_id, lambda s: task_states.deliver_notes(s, delivered) if s["state"] == "in_progress" else s, "submit",
        ), delivered, ctx)
    cwd, judge = task_context.workspace_path(record), task_context.freshness_judge(record, cfg, ctx)
    info = _validate_review_start(task_id, task, record, agent, cfg, cwd, judge, allow_empty_diff, ctx)
    warnings = info.warnings
    run = _build_review_run(task_id, task, record, info, cwd, judge, cfg, whole, ctx)
    delta, selected = run.get("delta"), cast(ReviewRun, {})

    def reserve(state: State) -> State:
        if state["state"] not in ("in_progress", "in_review", "to_merge"):
            task_states.reject(state, "review", "the task changed while reserving the review")
        if state["state"] == "in_progress":  # the first review hands over the notes and moves the task
            state = task_states.deliver_notes(state, delivered)
            if state["state"] == "blocked":
                return state
            state = task_states.transition(state, "submit")
        if (state.get("review_period", 0) != run["period"]
                or review_policy.findings(state, REVIEW) != run["previous_findings"]):
            raise proof.invalid("review context changed while reserving; request it again")
        active = [r for r in review_status.review_runs_of(state) if r["status"] in task_states.UNFINISHED_RUNS]
        if active:
            previous = active[-1]
            if (previous["commit"] != run["commit"] or previous["design_digest"] != run["design_digest"]
                    or not review_status.context_matches(previous, task, state, cfg, ctx)):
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
        warnings = warnings + task_cards.card(task, reserved, ctx)
    since = selected.get("delta")
    prompt = _launch_prompt(task, selected,
                            review_status.review_report(reserved, since["from_run"]) if since else None, cwd, ctx)
    data: dict[str, Any] = {
        "task": task_id, "agent": selected["agent"], "model": selected["model"], "review_id": selected["id"],
        "prompt": prompt, "launched": False, "run": selected, "notes": delivered, "paused": False,
        "next_step": f"swfactory task wait {task_id} --review {selected['id']} --timeout 1800 --json",
        **({"delta": since} if since else {})}
    if selected["id"] != run["id"]:
        return {**data, "reused": True}, warnings
    receipt, launch_warnings = _spawn_reviewer(task_id, record, run, info, prompt, cfg, cwd, delivered, ctx)
    return {**data, "launched": True, **receipt,
            "run": _find(ctx.store.read_task(task_id) or empty_state(task_id), run["id"])}, warnings + launch_warnings


def update_run(task_id: str, run_id: str, fields: dict[str, Any], ctx: Context) -> None:
    _set(ctx.store, task_id, run_id, fields)


def _set(store: TaskStore, task_id: str, run_id: str, fields: dict[str, Any]) -> None:
    def apply(state: State) -> State:
        for run in state.get("review_runs", []):
            if run["id"] == run_id:
                # An agent may deliver before Orca returns its launch receipt.
                if run["status"] in ("completed", "cancelled"):
                    run.update(cast(ReviewRun, {k: v for k, v in fields.items() if k != "status"}))
                else:
                    run.update(cast(ReviewRun, fields))
        return state

    store.update_task(task_id, apply, "review_launch")


SEVERITIES = ("blocker", "major", "minor")
FINDING_KINDS = ("quality", "conformance", "rule")
VERDICTS = ("pass", "fail")


def _review_report(path: Path) -> dict[str, Any]:
    problems: list[str] = []
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FactoryError("review_invalid", f"{path} is not a readable JSON file: {exc}", EXIT_PRECONDITION) from exc
    if not isinstance(report, dict):
        problems.append("the review must be a JSON object")
        report = {}
    if not isinstance(report.get("commit"), str) or not re.fullmatch(r"[0-9a-f]{7,40}", report["commit"]):
        problems.append("commit must be the reviewed commit (git rev-parse HEAD)")
    if report.get("verdict") not in VERDICTS:
        problems.append(f"verdict must be one of {', '.join(VERDICTS)}")
    findings = report.get("findings")
    if not isinstance(findings, list):
        problems.append("findings must be a list")
        findings = []
    for number, finding in enumerate(findings, start=1):
        if not isinstance(finding, dict):
            problems.append(f"finding {number} must be an object")
            continue
        if finding.get("severity") not in SEVERITIES:
            problems.append(f"finding {number}: severity must be one of {', '.join(SEVERITIES)}")
        if finding.get("kind") not in FINDING_KINDS:
            problems.append(f"finding {number}: kind must be one of {', '.join(FINDING_KINDS)}")
        if not isinstance(finding.get("problem"), str) or not finding["problem"].strip():
            problems.append(f"finding {number}: problem is required")
    if problems:
        raise FactoryError("review_invalid", f"{path} is not a valid review", EXIT_PRECONDITION, problems)
    return {key: report[key] for key in ("commit", "verdict", "findings", "coverage", "finding_status", "diagnosis")
            if key in report}


def complete_from_source(task_id: str, run_id: str, source: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Complete a review from a file path or `-` (reading JSON from stdin)."""
    if source == "-":
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "review.json"
            path.write_text(sys.stdin.read(), encoding="utf-8")
            return complete(task_id, run_id, path, ctx)
    return complete(task_id, run_id, Path(source).resolve(), ctx)


def complete(task_id: str, run_id: str, path: Path, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    task, record = task_catalog.started_task(task_id, ctx)
    report = _review_report(path)
    report = json.loads(redact_secrets(json.dumps(report)))
    run = _find(record, run_id)
    cwd = task_context.workspace_path(record)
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
    recorded = False

    def apply(state: State) -> State:
        nonlocal recorded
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
        current = (review_status.digest(task, ctx) == run["design_digest"] and cwd.is_dir()
                   and git.run(["rev-parse", "HEAD"], cwd) == run["commit"] and git.is_clean(cwd))
        # A task paused by a usage limit is still under review: another agent's report counts.
        phase = state.get("blocked_from") if task_states.limited(state) else state["state"]
        valid_phase = phase == "in_review" or (phase == "to_merge" and "incoming" in (run.get("delta") or {}))
        historical = (not current or newer or active["status"] == "cancelled" or not valid_phase
                      or run.get("period", 0) != state.get("review_period", 0)
                      or not review_status.context_matches(run, task, state, task_context.task_config(ctx), ctx))
        submitted = json.loads(json.dumps(report))
        # Historical reports are assessed against the context they actually saw.
        prepared = review_policy.prepare(json.loads(json.dumps(report)), run_id, state,
                                         run["previous_findings"] if historical else None)
        round_number = 1 + sum(r["type"] == run["type"] for r in state["reviews"])
        saved.update(**prepared, type=REVIEW, reviewer=run["agent"], round=round_number, run_id=run_id,
                     design_digest=run["design_digest"], historical=historical, at=now(),
                     period=run.get("period", 0), submitted_report=submitted)
        if active["status"] != "cancelled":
            active["status"] = "completed"
            active["completed_at"] = now()
        recorded = True
        return review_policy.append(state, cast(ReviewReport, saved), task_context.task_config(ctx))

    updated = ctx.store.update_task(task_id, apply, "review")
    lines = task_cards.card(task, updated, ctx)
    if recorded and not saved["historical"]:
        lines += _tell_lead(task, updated, cast(ReviewReport, saved), ctx)
    return {"task": task_id, "state": updated["state"], "review": saved}, lines


def _tell_lead(task: dict[str, Any], record: State, saved: ReviewReport, ctx: Context) -> list[str]:
    """Send the result and the next step to the task's newest lead if it is alive and idle: it may have ended
    its turn while the review ran, and nothing else wakes it. A busy one reads the result itself. Never
    raises; returns a warning line when the lead could not be told."""
    task_id = task["id"]
    try:
        leads = [r for r in runs.by_subject(ctx.store.root).get(("task", task_id), []) if r["role"] == "lead"]
        lead = leads[-1] if leads else None
        # Only a lead that ended its turn: a note would resume the session over an unanswered question.
        if (lead is None or lead.get("agent_state") != "idle" or runs.liveness(lead) != "alive"
                or run_control.reply_refusal(lead, None)):
            return []
        run_control.reply(ctx.store.root, lead["id"], _result_note(task_id, record, saved), kind="note",
                          by="swfactory")
    except (FactoryError, OSError, ValueError, KeyError) as exc:
        code = exc.code if isinstance(exc, FactoryError) else type(exc).__name__
        return [f"The lead agent was not told of this review ({code})."]
    return []


def _result_note(task_id: str, record: State, saved: ReviewReport) -> str:
    passed = saved["verdict"] == "pass"
    counts = ", ".join(f"{n} {severity}" for severity in SEVERITIES
                       if (n := sum(f["severity"] == severity for f in saved["findings"])))
    result = f"The review of {task_id} {'passed' if passed else 'failed'}" + (f" ({counts})" if counts else "")
    if record["state"] == "blocked":
        return f"{result} and the task is blocked ({record.get('blocked_reason')}): tell the person."
    if record["state"] == "to_merge":  # the review of the code that came in from the base
        if passed:
            return f"{result}: publish again with `swfactory task publish {task_id}`."
        return f"{result}: tell the person, who asks for changes (`swfactory task rework {task_id}`) or merges."
    if passed:
        return f"{result}: run `swfactory task finish {task_id}`."
    return (f"{result}: read the findings (`swfactory task show {task_id} --full`), fix them, verify and run "
            f"`swfactory task review {task_id}` again.")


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
        record = ctx.store.read_task(task_id) or empty_state(task_id)
        run = _find(record, run_id)
        report = review_status.review_report(record, run_id)
        if not report and run["status"] in task_states.UNFINISHED_RUNS and time.monotonic() >= look_at:
            look_at = time.monotonic() + LIMIT_SECONDS
            stopped = limits.review_limited(task_id, run_id, ctx)
            if stopped:
                return {"task": task_id, "run": run, "review": None, "pending": False, "limited": stopped,
                        "next_step": limits.WAIT_NEXT.format(task=task_id)}
            condition = review_status.reviewer_condition(ctx.store.root, run)
            waiting = condition[1] if condition and condition[0] == "waiting" else None
            if condition and condition[0] == "stalled":
                if deliver(ctx.store.root, review_status.agent_record(ctx.store.root, run)) in ("delivered", "over"):
                    continue  # its report was valid, or the review ended meanwhile: the next look finds it
                return {"task": task_id, "run": run, "review": None, "open": review_status.open_reviews(record),
                        "pending": False, "stalled": condition[1],
                        "next_step": _stalled_next(task_id, run, ctx, condition[1])}
        if report or run["status"] in ("cancelled", "launch_failed") or time.monotonic() >= deadline:
            pending = not report and run["status"] not in ("cancelled", "launch_failed")
            data = {"task": task_id, "run": run, "review": report, "open": review_status.open_reviews(record),
                    "pending": pending}
            if pending:
                data["next_step"] = f"swfactory task wait {task_id} --review {run_id} --timeout 1800 --json"
                if waiting:
                    data["waiting_for_person"] = waiting
            return data
        time.sleep(min(0.2, max(0, deadline - time.monotonic())))


def _stalled_next(task_id: str, run: ReviewRun, ctx: Context, reason: str = "") -> str:
    """Cancel the stalled review and request another, with the repository's other agent when there is one."""
    stored = ctx.store.read_task(task_id)
    attempts = stored.get("attempts") if stored else None
    agent_on_attempt = attempts[-1].get("agent") if attempts else None
    other = agent_on_attempt if agent_on_attempt not in (None, run["agent"]) else None
    again = f"swfactory task review {task_id}" + (f" --agent {other}" if other else "") + " --json"
    cancel_reason = ("the reviewer's window never opened"
                     if reason == "the reviewer's window never opened"
                     else "reviewer ended without a result")
    return (f'swfactory task review-cancel {task_id} --review {run["id"]} --reason "{cancel_reason}" --json, '
            f'then {again}')


def deliver(root: Path, agent: runs.Run) -> str:
    """Complete the review of this reviewer's agent from the report file it saved, the same way
    `review-complete` does (masking, checks, idempotence). "delivered"; "none" (no file); "over" (the review
    is not open any more: completed or cancelled); "invalid" (the file is refused, and why is recorded in the
    review run; the same file is not read again). Never raises."""

    task_id, run_id = (agent.get("subject") or {}).get("id"), agent.get("review_id")
    if agent.get("role") != "reviewer" or not task_id or not run_id:
        return "none"
    store = TaskStore(root, {"via": "launcher"})
    stored = store.read_task(task_id)
    run = next((r for r in (stored.get("review_runs", []) if stored else []) if r["id"] == run_id), None)
    if run is None or run["status"] in ("completed", "cancelled"):
        return "over"
    path = report_file(root, run_id)
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return "none"
    delivery = run.get("delivery")
    if (delivery.get("file") if delivery else None) == stamp:
        return "invalid"
    try:
        complete(task_id, run_id, path, Context(paths.main_checkout(Path(agent["cwd"])), store))
    except (FactoryError, OSError, ValueError, KeyError) as exc:
        reason = exc.message if isinstance(exc, FactoryError) else f"{type(exc).__name__}: {exc}"
        with contextlib.suppress(FactoryError, OSError):
            _set(store, task_id, run_id, {"delivery": {"file": stamp, "error": redact_secrets(reason), "at": now()}})
        return "invalid"
    return "delivered"


def supervise(root: Path, agent: runs.Run, ended: bool = False) -> bool:
    """What the launcher of a reviewer's agent asks about every second (`ended`: the agent is gone): deliver
    the saved report once the agent has been idle for the grace, and say whether the review is over (recorded
    and idle past the grace or past `CLOSE_CEILING`, or cancelled past the grace; `ended` closes at once) so
    that the launcher closes the agent. Never raises."""
    grace = delivery_grace()
    task_id, run_id = (agent.get("subject") or {}).get("id"), agent.get("review_id")
    if agent.get("role") != "reviewer" or not task_id or not run_id:
        return False
    stored = TaskStore(root).read_task(task_id)
    run = next((r for r in (stored.get("review_runs", []) if stored else []) if r["id"] == run_id), None)
    if run is None:
        return False
    is_ended = ended or agent.get("agent_state") == "ended"
    if run["status"] == "cancelled":
        return is_ended or review_status.age(run.get("cancelled_at")) >= grace
    if run["status"] == "completed":
        if is_ended:
            return True
        since_done = review_status.age(run.get("completed_at"))
        return since_done >= CLOSE_CEILING or (agent.get("agent_state") == "idle" and since_done >= grace)
    if is_ended or (agent.get("agent_state") == "idle" and review_status.age(agent.get("last_event_at")) >= grace):
        return deliver(root, agent) == "delivered" and is_ended
    return False


def _newest(task_id: str, ctx: Context) -> str:
    _, record = task_catalog.started_task(task_id, ctx)
    runs = review_status.review_runs_of(record)
    if not runs:
        raise FactoryError("review_not_found", f"no review to wait for in {task_id}", EXIT_PRECONDITION,
                           next=f"swfactory task review {task_id}")
    unfinished = [r for r in runs if r["status"] in task_states.UNFINISHED_RUNS]
    return str((unfinished or runs)[-1]["id"])


def cancel(task_id: str, run_id: str, reason: str, ctx: Context) -> dict[str, Any]:
    if not reason.strip():
        raise FactoryError("review_invalid", "a cancellation reason is required", EXIT_PRECONDITION)

    def apply(state: State) -> State:
        _find(state, run_id)
        for run in state.get("review_runs", []):
            if run["id"] == run_id and run["status"] != "completed":
                run["status"] = "cancelled"
                run["cancelled_at"] = now()
                run["cancel_reason"] = reason
        return state

    state = ctx.store.update_task(task_id, apply, "review_cancelled")
    run = _find(state, run_id)
    agent = runs.read(ctx.store.root, str(run["agent_run"])) if run.get("agent_run") else None
    # Its agent has nothing left to do; never the one running this command, nor a lead.
    if (run["status"] == "cancelled" and agent and agent["role"] == "reviewer"
            and os.environ.get(runs.RUN_VARIABLE) != agent["id"]):
        run_control.stop(ctx.store.root, agent["id"])
    return {"task": task_id, "run": run}
