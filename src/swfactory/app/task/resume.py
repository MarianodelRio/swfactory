"""`task resume`: the person resumes a task blocked by a usage limit (the same sessions, or a fresh
lead) or continues an interrupted task's lead session. Detection of the limit is in `limits`.

Raises FactoryError with these codes (EXIT_PRECONDITION, but `launch_unconfirmed`):
- agent_limited: resume or relaunch while the provider is still at its limit.
- terminal_still_open: `resume --relaunch` could not make sure the previous agents are gone.
- session_alive, session_unknown: an interrupted task whose lead cannot be resumed.
Plus `approval_not_valid`, `invalid_transition`, `workspace_missing`, `not_claimed`,
`run_not_found` and `launch_unconfirmed`.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from swfactory.adapters import hosts, names
from swfactory.app import task_context, workspaces
from swfactory.app.agents import limits, replies, run_control, spawn
from swfactory.app.review import reviewers, reviews
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import launch as task_launch
from swfactory.app.task_context import Context
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, EXIT_UNAVAILABLE, FactoryError
from swfactory.domain import limit_text, task_states
from swfactory.domain.records import Attempt
from swfactory.store import runs
from swfactory.store.state import State, now

RESUME_LEAD = ("The usage limit has reset. Continue {task} where you left off; check "
               "`swfactory task show {task} --json --full` first.")
RESUME_INTERRUPTED = ("Your previous session was interrupted. Continue {task} where you left off; "
                      "check `swfactory task show {task} --json --full` and the workspace state first.")
RESUME_REVIEWER = ("The usage limit has reset. Continue review {review} of {task} and deliver it with "
                   "`swfactory task review-complete {task} --review {review} --file <path> --json`.")
RELAUNCHED = ("Relaunched after a usage limit: the previous lead (attempt {attempt}) stopped at {time}; its "
              "unfinished reviews were cancelled. Continue from the task's state (`swfactory task show {task} "
              "--json --full`), do not start over.")


def resume(task_id: str, ctx: Context, relaunch: bool = False) -> tuple[dict[str, Any], list[str]]:
    """The person resumes a task blocked by a usage limit (in the same sessions, or with a fresh
    lead on the account that is active in Orca now) or continues an interrupted task's lead
    session in the same attempt and workspace. One at a time per task."""
    task_catalog.started_task(task_id, ctx)
    with system.exclusive_lock(ctx.store.root / f".{task_id}.resume.mutex"):
        task, record = task_catalog.started_task(task_id, ctx)
        if not task["approved"]:
            raise FactoryError("approval_not_valid",
                               f"{task['change']} is awaiting approval: approve the design again before resuming",
                               EXIT_PRECONDITION)
        if task_states.limited(record):
            return (_relaunch if relaunch else _resume_sessions)(task, record, ctx)
        why = (record["state"] or "") + (f" ({record['blocked_reason']})" if record["state"] == "blocked" else "")
        if relaunch:
            task_states.reject(record, "resume",
                               f"--relaunch is only for a task blocked by a usage limit (it is {why})")
        if record["state"] not in ("interrupted", *task_states.WORKING):
            task_states.reject(record, "resume", f"it is {why}, not interrupted or blocked by a usage limit")
        return _resume_interrupted(task, record, ctx)


def _resume_interrupted(task: dict[str, Any], record: State, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Continue the lead's own session for an interrupted task (or one whose lead run finished),
    in the same attempt and workspace. A task under review stays so: its reviews go on, as with the lead alive."""
    task_id = task["id"]
    if not record.get("workspace") or not workspaces.exists(task_context.workspace_path(record)):
        raise FactoryError("workspace_missing", f"the workspace of {task_id} no longer exists", EXIT_PRECONDITION)
    lead_id = record["attempts"][-1].get("run")
    lead = runs.read(ctx.store.root, lead_id) if lead_id else None
    live = runs.liveness(lead) if lead else "unknown"
    if record["state"] in task_states.WORKING and live != "finished":
        task_states.reject(record, "resume", f"it is {record['state']} and its lead agent has not finished")
    if live == "alive":
        raise FactoryError("session_alive",
                           f"the lead agent of {task_id} is still alive: continue in its terminal",
                           EXIT_PRECONDITION)
    if not lead or not lead.get("session_id"):
        raise FactoryError("session_unknown",
                           f"the lead agent of {task_id} left no session to resume: "
                           f"use swfactory task recover {task_id}", EXIT_PRECONDITION,
                           next=f"swfactory task recover {task_id}")

    attempt_id = record["attempts"][-1]["id"]
    previous_state = record["state"]

    def apply(state: State) -> State:
        if state["state"] not in ("interrupted", *task_states.WORKING) or state["attempts"][-1]["id"] != attempt_id:
            task_states.reject(state, "resume", "its state changed meanwhile")
        resumed = task_states.transition(state, "resume")
        if any(r["status"] in task_states.UNFINISHED_RUNS for r in state.get("review_runs", [])):
            resumed["state"] = "in_review"  # it was interrupted there: a report only counts in that state
        return resumed

    def undo(state: State) -> State:
        if state["state"] == updated["state"]:
            state["state"] = previous_state
        return state

    earlier = spawn.find(ctx.store.root, lead["subject"], "lead", attempt_id) or lead
    updated = ctx.store.update_task(task_id, apply, "resume")
    try:
        now_run = _continue(ctx, lead["id"], RESUME_INTERRUPTED.format(task=task_id))
    except BaseException as exc:  # also Ctrl-C: never a task in progress without its lead
        opened = spawn.find(ctx.store.root, lead["subject"], "lead", attempt_id)
        if isinstance(exc, FactoryError) and exc.unconfirmed and opened and opened["id"] != earlier["id"]:
            # The opener did not confirm: that agent may still start, so it is the lead and nobody opens a second one
            task_context.set_attempt(ctx, task_id, {"run": opened["id"]}, "launch_unconfirmed")
            terminal = opened.get("terminal") or lead.get("terminal")
            opener_name = str((terminal.get("opener") if terminal else None) or hosts.LEGACY_OPENER)
            found = hosts.opener(opener_name)
            label = found.label if found is not None else opener_name
            raise FactoryError(
                "launch_unconfirmed",
                f"{label} did not confirm the launch ({exc.message}); an agent may have started. "
                f"Check the workspace's terminal; if no agent is there, use swfactory task recover {task_id}",
                EXIT_UNAVAILABLE,
            ) from exc
        ctx.store.update_task(task_id, undo, "resume_failed")
        raise
    if now_run != lead["id"]:
        task_context.set_attempt(ctx, task_id, {"run": now_run}, "resumed")
    warnings = _manual_command(ctx, now_run) + task_cards.card(task, updated, ctx)
    return {"task": task_id, "state": updated["state"], "sent": [now_run]}, warnings


def _still_limited(record: State, hint: str) -> FactoryError:
    limit: Mapping[str, Any] = record.get("limit") or {}
    summary = limit_text.describe(limit, labels=names.NAMES).removeprefix("⏸ ")
    return FactoryError("agent_limited", f"{summary}: {hint}", EXIT_PRECONDITION,
                        next=f"swfactory task resume {record['task']}, once the limit resets")


def _continue(ctx: Context, run_id: str, prompt: str) -> str:
    """Make the agent of the run `run_id` go on with `prompt`: in its own terminal if its launcher is
    alive, else in a new run that resumes its session. The id of the run that holds the agent now."""
    run = runs.read(ctx.store.root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION)
    if runs.liveness(run) == "alive":
        run_control.command(ctx.store.root, run_id, "restart", prompt)
        return run_id
    return str(replies.resume_in_new_run(ctx, run, prompt)["id"])


def _manual_command(ctx: Context, run_id: str) -> list[str]:
    """A resumed agent of a manual run waits for the person: the warning carries the command to run."""
    run = runs.read(ctx.store.root, run_id)
    terminal = run.get("terminal") if run else None
    if run is None or (terminal.get("opener") if terminal else None) != "manual" or runs.liveness(run) == "alive":
        return []
    return [f"{run_id} was not opened: {spawn.message(run)}"]


def _can_continue(ctx: Context, run_id: str | None) -> bool:
    """Whether the agent of that run can go on: its launcher is alive, or it left a session to resume."""
    run = runs.read(ctx.store.root, run_id) if run_id else None
    return run is not None and (runs.liveness(run) == "alive" or bool(run.get("session_id")))


def _resume_sessions(task: dict[str, Any], record: State, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    task_id = task["id"]
    if not limits.can_resume(record, ctx.accounts()):
        raise _still_limited(record, "wait for the reset, or switch the account and use --relaunch")
    found = limits.evaluate(record, ctx, limits.scan(record, ctx, Path.home()))
    stopped = {s["review_id"] for s in (found or {}).get("sessions", [])}
    review_runs = [r for r in record.get("review_runs", [])
                 if r["id"] in stopped and r["status"] in task_states.UNFINISHED_RUNS]
    lead = record["attempts"][-1].get("run")
    if lead and not _can_continue(ctx, lead):
        warning = (f"the lead agent of {task_id} ended and left no session to resume, so it stays blocked: "
                   f"use swfactory task resume {task_id} --relaunch")
        return {"task": task_id, "state": record["state"], "sent": []}, [warning]

    previous = {key: record.get(key) for key in ("state", "blocked_reason", "blocked_from", "limit", "limit_ack")}

    def apply(state: State) -> State:
        if not task_states.limited(state):
            task_states.reject(state, "resume", "it is no longer blocked by a usage limit")
        return task_states.transition(state, "unblock")

    updated = ctx.store.update_task(task_id, apply, "resume")
    sent: list[str] = []
    warnings: list[str] = []
    for run in review_runs:
        problem = f"the reviewer of review {run['id']} was not resumed"
        advice = f"cancel it (swfactory task review-cancel {task_id} --review {run['id']}) and request it again"
        agent_run = run.get("agent_run")
        if not agent_run:
            warnings.append(f"{problem}: no agent run is recorded for it; {advice}")
            continue
        if not _can_continue(ctx, agent_run):
            warnings.append(f"{problem}: its agent ended and left no session to resume; {advice}")
            continue
        try:
            now_run = _continue(ctx, agent_run, RESUME_REVIEWER.format(review=run["id"], task=task_id))
            if now_run != agent_run:
                reviews.update_run(task_id, run["id"], {"agent_run": now_run}, ctx)
            sent.append(now_run)
            warnings += _manual_command(ctx, now_run)
        except FactoryError as exc:
            warnings.append(f"{problem}: {exc.message}; {advice}")
    if not lead:
        warnings.append(f"no agent run is recorded for the lead of {task_id}: tell it to continue yourself")
    else:
        try:
            now_run = _continue(ctx, lead, RESUME_LEAD.format(task=task_id))
            if now_run != lead:
                task_context.set_attempt(ctx, task_id, {"run": now_run}, "resumed")
            sent.append(now_run)
            warnings += _manual_command(ctx, now_run)
        except FactoryError:
            ctx.store.update_task(task_id, lambda state: cast(State, {**state, **previous}), "resume_failed")
            raise
    warnings += task_cards.card(task, updated, ctx)
    return {"task": task_id, "state": updated["state"], "sent": sent}, warnings


def _relaunch(task: dict[str, Any], record: State, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Stop every agent of the task, check they are gone, cancel its unfinished reviews, open a
    new attempt and launch its lead; the first failure stops it."""
    task_id = task["id"]
    if not limits.can_relaunch(record, ctx.accounts()):
        raise _still_limited(record, "relaunch needs another active account below 100 %, or the reset")
    previous = record["attempts"][-1]
    agent, reviewer = previous.get("agent"), previous.get("reviewer")  # their models: the config's
    reviewers.launch_choices(agent, reviewer, ctx)  # fail early
    if not workspaces.exists(task_context.workspace_path(record)):
        raise FactoryError("workspace_missing", f"the workspace of {task_id} no longer exists",
                           EXIT_PRECONDITION)
    if ctx.store.read_claim(task_id) is None:
        raise FactoryError("not_claimed", f"{task_id} has no claim to reassign", EXIT_PRECONDITION,
                           next=f"swfactory task show {task_id}")
    if not previous.get("run"):
        raise FactoryError("terminal_still_open",
                           f"no agent run is recorded for the lead of {task_id}: close its terminal, then use "
                           f"swfactory task recover {task_id}", EXIT_PRECONDITION)

    unfinished = [r for r in record.get("review_runs", []) if r["status"] in task_states.UNFINISHED_RUNS]
    live = list(dict.fromkeys([previous["run"], *(r["agent_run"] for r in unfinished if r.get("agent_run"))]))
    for run_id in live:
        run_control.stop(ctx.store.root, run_id)  # a failure shows in the check below
    for run_id in live:
        if runs.liveness_of(ctx.store.root, run_id) == "alive":
            raise FactoryError("terminal_still_open",
                               f"the agent {run_id} of {task_id} could not be stopped: close its terminal and "
                               "try again; nothing was launched", EXIT_PRECONDITION)
    for run in unfinished:
        reviews.cancel(task_id, run["id"], "usage limit: relaunched", ctx)

    number = previous["id"] + 1

    def apply(state: State) -> State:
        if not task_states.limited(state) or state["attempts"][-1]["id"] != previous["id"]:
            task_states.reject(state, "resume", "it is no longer blocked by a usage limit")
        last = state["attempts"][-1]
        last["ended_at"] = now()
        last["result"] = "replaced"
        last["limit"] = state.get("limit")
        inherited = {key: last.get(key) for key in task_launch.AGENT_CHOICES}
        state["attempts"].append(cast(Attempt, {**task_context.new_attempt(number), **inherited, "inherited": True,
                                                "relaunched_after": task_states.USAGE_LIMIT}))
        return task_states.transition(state, "recover")

    ctx.store.update_task(task_id, apply, "recover")
    ctx.store.reassign_claim(task_id, number)
    limit = record.get("limit")
    stopped = limit_text.format_reset_time(limit.get("seen_at") if limit else None) or "an unknown time"
    run_id = previous["run"]
    assert run_id is not None
    agent_run = runs.read(ctx.store.root, run_id)
    terminal = agent_run.get("terminal") if agent_run else None
    prefer = terminal.get("opener") if terminal else None
    note = RELAUNCHED.format(attempt=previous["id"], time=stopped, task=task_id)
    try:
        data, warnings = task_launch.launch(task_id, agent, reviewer, ctx, note=note, terminal=prefer)
    except FactoryError as exc:
        if exc.code != "launch_unconfirmed":
            exc.message = (f"{task_id} has a new attempt but its lead agent did not start: {exc.message}. "
                           f"Launch it with /factory-build {task_id}")
        raise
    return {**data, "state": "in_progress", "attempt": number}, warnings
