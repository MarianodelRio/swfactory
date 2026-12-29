"""Pure deterministic explanation ("why") for tasks, changes, and ideas.

No files, no clock, no git: `at` is passed as a parameter so equal facts yield identical output.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

from swfactory.core.clock import parse_time
from swfactory.core.languages import say
from swfactory.core.output import mask_secrets
from swfactory.domain import task_states, why_steps

Who = Literal["person", "agent", "factory", "ci", "nobody"]
RefType = Literal["task", "change", "pr", "run", "provider", "file", "category", "why_code"]

PARAM_MAX_CHARS = 160
QUIET_MINUTES = 10


class WhyRef(TypedDict):
    type: RefType
    id: str


class Why(TypedDict):
    code: str
    text: str
    msg: dict[str, Any]
    who: Who
    next: str
    next_msg: dict[str, Any]
    command: str | None
    since: str | None
    refs: list[WhyRef]
    partial: bool


@dataclass(frozen=True)
class RunFact:
    id: str
    role: str
    state: str
    liveness: str = "alive"
    provider_name: str = "Agent"
    error_kind: str | None = None
    detail: str | None = None
    question: str | None = None
    end_reason: str | None = None
    created_at: str | None = None
    last_event_at: str | None = None
    ended_at: str | None = None
    has_session: bool = False
    subagent_running: bool = False


@dataclass(frozen=True)
class TaskFacts:
    id: str
    change: str
    state: str
    approved: bool = True
    depends_on: tuple[str, ...] = ()
    dep_states: dict[str, str] = field(default_factory=dict)
    dep_facts: dict[str, TaskFacts] = field(default_factory=dict)
    in_todo: bool = True
    cleanup_pending: bool = False
    merged_at: str | None = None
    entered_at: str | None = None
    broken_link: bool = False
    blocked_reason: str | None = None
    blocked_suggestion: str | None = None
    designer_busy: bool = False
    limit_name: str | None = None
    limit_until: str | None = None
    limit_resets_at: str | None = None
    limit_seen_at: str | None = None
    limit_can_resume: bool | None = None
    liveness: str | None = None
    lead_run: RunFact | None = None
    reviewer_run: RunFact | None = None
    start_failed_reason: str | None = None
    start_failed_at: str | None = None
    pilot_held_action: str | None = None
    pilot_held_error: str | None = None
    pilot_held_at: str | None = None
    pilot_held_code: str | None = None
    starting_since: str | None = None
    sensitive_waiting: str | None = None
    sensitive_expired: str | None = None
    verify_state: str | None = None
    verify_position: int | None = None
    verify_step: str | None = None
    verify_since: str | None = None
    pause_requested_at: str | None = None
    review_status: str | None = None
    review_round: int = 1
    review_id: str | None = None
    review_requested_at: str | None = None
    review_completed_at: str | None = None
    reviewer_ended_at: str | None = None
    checks_failed: tuple[str, ...] = ()
    checks_failed_at: str | None = None
    rework_round: int | None = None
    rework_at: str | None = None
    checkpoint_at: str | None = None
    checkpoint_next: str | None = None
    attempt_started_at: str | None = None
    unpublished: bool = False
    published_at: str | None = None
    base_branch: str = "main"
    pr_number: int | None = None
    pr_closed: bool = False
    landing_since: str | None = None
    ci_checked: bool = False
    ci_state: str | None = None
    ci_error: str | None = None
    scanning_blocked_count: int = 0
    scanning_pending: bool = False
    merge_wait_error: str | None = None
    merge_wait_checked_at: str | None = None
    merge_failed: Mapping[str, Any] | None = None  # why the last merge of this work failed: text, msg, at


CODES: frozenset[str] = frozenset({
    "start_failed", "pilot_held", "starting", "merged_cleanup", "done",
    "design_not_approved", "waiting_dependency", "not_queued", "ready_to_start",
    "workspace_missing", "usage_limit", "design_changed", "design_change_requested",
    "paused", "review_stuck", "blocked",
    "setup_failed", "account_error", "agent_asks", "agent_permission", "agent_unstarted", "agent_error",
    "pr_closed", "agent_closed", "category_approval", "approval_expired",
    "checks_queued", "checks_running", "pause_requested",
    "review_running", "reviewer_ended", "fixing_findings", "findings_unattended",
    "agent_idle", "checks_failed", "changes_requested", "agent_starting",
    "working_quiet", "working", "agent_unknown",
    "incoming_review_running", "incoming_findings", "incoming_review_needed",
    "merging", "ci_failed", "ci_running", "ci_unreadable", "scanning_blocked", "scanning_pending", "merge_failed",
    "not_published", "pushed_no_pr", "merge_unchecked", "ready_to_merge", "finished",
    "unknown",
})

def clean_param(value: Any, limit: int = PARAM_MAX_CHARS) -> str:
    masked = mask_secrets(str(value or ""))
    line = " ".join(masked.split())
    if len(line) <= limit:
        return line
    return line[: limit - 1].rstrip() + "…"


def make_why(
    code: str,
    who: Who,
    text_msg: dict[str, Any],
    next_msg: dict[str, Any],
    *,
    command: str | None = None,
    since: str | None = None,
    refs: list[WhyRef] | None = None,
    partial: bool = False,
) -> Why:
    return {
        "code": code,
        "text": str(text_msg["text"]),
        "msg": text_msg["msg"],
        "who": who,
        "next": str(next_msg["text"]),
        "next_msg": next_msg["msg"],
        "command": command,
        "since": since,
        "refs": refs or [],
        "partial": partial,
    }


def _lead_working(f: TaskFacts) -> bool:
    lead = f.lead_run
    if lead is None or lead.liveness != "alive":
        return False
    return lead.state in ("working", "waiting_review") or lead.subagent_running


def _minutes_between(older: str | None, newer: str) -> int | None:
    t0 = parse_time(older)
    t1 = parse_time(newer)
    if t0 is None or t1 is None:
        return None
    return max(0, int((t1 - t0).total_seconds() // 60))


def limit_who(can_resume: bool | None, resets_at: str | None, at: str) -> Who:
    if can_resume is not None:
        return "person" if can_resume else "nobody"
    reset_dt = parse_time(resets_at)
    now_dt = parse_time(at)
    if reset_dt is not None and now_dt is not None:
        return "nobody" if now_dt < reset_dt else "person"
    return "person"


def limit_text(name: str, until: str | None) -> dict[str, Any]:
    if until:
        return say("{name} usage limit until {until}.", name=name, until=clean_param(until))
    return say("{name} usage limit reached.", name=name)


_make = make_why


def _run_attention(run: RunFact | None, task_id: str, *, allow_ended_error: bool = False) -> Why | None:
    if run is None:
        return None
    refs: list[WhyRef] = [{"type": "run", "id": run.id}]
    if run.state == "setup_failed" or run.end_reason == "setup_failed":
        return _make(
            "setup_failed", "person",
            say("Preparing the workspace failed; the agent did not start."),
            say("Fix it, then run the setup again."),
            command=f"swfactory task setup {task_id}",
            since=run.ended_at or run.last_event_at,
            refs=refs,
        )
    if run.error_kind == "account" and (run.state == "error" or (allow_ended_error and run.liveness == "finished")):
        return _make(
            "account_error", "person",
            say("{name} cannot use your account.", name=run.provider_name),
            say("Fix the account, or continue with another agent."),
            command=f"swfactory task resume {task_id} --relaunch",
            since=run.last_event_at or run.ended_at,
            refs=refs,
        )
    if run.liveness != "alive" and run.state != "unstarted":  # no terminal was opened: nothing runs yet
        return None
    if run.state == "asking":
        q = clean_param(run.question or run.detail or "…")
        return _make(
            "agent_asks", "person",
            (say("The reviewer asks: {question}", question=q) if run.role == "reviewer"
             else say("The agent asks: {question}", question=q)),
            say("Answer in its terminal."),
            since=run.last_event_at,
            refs=refs,
        )
    if run.state == "waiting":
        return _make(
            "agent_permission", "person",
            (say("The reviewer waits for your permission.") if run.role == "reviewer"
             else say("The agent waits for your permission.")),
            say("Answer in its terminal."),
            since=run.last_event_at,
            refs=refs,
        )
    if run.state == "unstarted":
        return _make(
            "agent_unstarted", "person",
            (say("The reviewer waits for you to start it.") if run.role == "reviewer"
             else say("The agent waits for you to start it.")),
            say("Run its command in a terminal."),
            command=f"swfactory agent open {run.id}",
            since=run.created_at,
            refs=refs,
        )
    if run.state == "error":
        detail = clean_param(run.detail or "unknown error")
        return _make(
            "agent_error", "person",
            (say("The reviewer failed: {detail}", detail=detail) if run.role == "reviewer"
             else say("The agent failed: {detail}", detail=detail)),
            say("Open its terminal, or recover."),
            command=f"swfactory task recover {task_id}",
            since=run.last_event_at,
            refs=refs,
        )
    return None


def _checks_rule(f: TaskFacts) -> Why | None:
    if f.verify_state == "queued":
        return _make(
            "checks_queued", "factory",
            say("Checks wait their turn: {position} in line.", position=f.verify_position or 1),
            say("Start when the one ahead ends."),
            since=f.verify_since,
        )
    if f.verify_state == "running":
        text_msg = (say("Running checks: {step}.", step=clean_param(f.verify_step))
                    if f.verify_step else say("Running checks."))
        return _make(
            "checks_running", "factory",
            text_msg,
            say("Then review or finish."),
            since=f.verify_since,
        )
    return None


def _rule_start_failed(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if f.start_failed_reason is None:
        return None
    return _make("start_failed", "person",
                 say("Did not start: {reason}", reason=clean_param(f.start_failed_reason)),
                 say("Fix it, then run /factory-build {task}.", task=f.id), since=f.start_failed_at)


def _rule_pilot_held(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if f.pilot_held_action is None or f.state == "done":
        return None
    under = _explain_task(f, at, visited, start_after=_rule_pilot_held)["code"]
    if f.pilot_held_code is not None and not why_steps.same_step(f.pilot_held_action, f.pilot_held_code, under):
        return None
    error = clean_param(f.pilot_held_error or "unknown error")
    text = (say("The pilot could not resume it: {error}", error=error) if f.pilot_held_action == "resume"
            else say("The pilot could not merge it: {error}", error=error) if f.pilot_held_action == "merge"
            else say("The pilot could not fix its CI: {error}", error=error) if f.pilot_held_action == "ci_fix"
            else say("The pilot could not start it: {error}", error=error))
    # `refs` keeps what the task was before the hold.
    return _make("pilot_held", "person", text, say("Fix what it says and retry it, or do it yourself."),
                 since=f.pilot_held_at, command=f"swfactory pilot retry {f.id}",
                 refs=[{"type": "why_code", "id": under}])


def _rule_starting(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if f.starting_since is None:
        return None
    return _make(
        "starting", "factory",
        say("Starting: workspace and lead agent."),
        say("The agent begins soon."),
        since=f.starting_since,
    )


def _rule_done(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if f.state != "done":
        return None
    if f.cleanup_pending:
        return _make(
            "merged_cleanup", "person",
            say("Merged. Its workspace is still there."),
            say("Clean it up, or keep it."),
            command=f"swfactory task cleanup {f.id}",
            since=f.merged_at,
        )
    return _make(
        "done", "nobody",
        say("Merged."),
        say("Nothing to do."),
        since=f.merged_at,
    )


def _rule_pending_ready(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if f.state not in ("pending", "ready"):
        return None
    if not f.approved:
        return _make(
            "design_not_approved", "person",
            say("The design of {change} is not approved.", change=f.change),
            say("Approve it to unlock the task."),
            command=f"swfactory design approve {f.change}",
            refs=[{"type": "change", "id": f.change}],
        )
    for dep_id in f.depends_on:
        dep_state = f.dep_states.get(dep_id)
        if dep_state == "done":
            continue
        text_msg = (say("Waits for {dep} to be merged.", dep=dep_id)
                    if dep_state == "to_merge" else say("Waits for {dep} to be done.", dep=dep_id))
        refs: list[WhyRef] = [{"type": "task", "id": dep_id}]
        if dep_id in visited:
            return _make(
                "waiting_dependency", "person", text_msg,
                say("Break the dependency cycle."),
                refs=refs,
            )
        if dep_id in f.dep_facts:
            dep_why = _explain_task(f.dep_facts[dep_id], at, visited | {f.id})
            return _make(
                "waiting_dependency", dep_why["who"], text_msg,
                ({"text": dep_why["next"], "msg": dep_why["next_msg"]} if dep_why["code"] == "waiting_dependency"
                 else say("{dep}: {next}", dep=dep_id, next={"text": dep_why["text"], "msg": dep_why["msg"]})),
                since=dep_why["since"],
                refs=refs,
            )
        return _make(
            "waiting_dependency", "person", text_msg,
            say("Finish {dep} first.", dep=dep_id),
            refs=refs,
        )
    if not f.in_todo:
        return _make(
            "not_queued", "person",
            say("Ready; not in To do."),
            say("Send it to To do, or build it."),
            command=f"swfactory task todo {f.id}",
        )
    return _make(
        "ready_to_start", "person",
        say("Ready to start."),
        say("Start it."),
        command=f"swfactory task claim {f.id}",
    )


def _rule_workspace_missing(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if not f.broken_link:
        return None
    return _make(
        "workspace_missing", "person",
        say("Its workspace folder is gone."),
        say("Recover it."),
        command=f"swfactory task recover {f.id}",
    )


def _rule_usage_limit(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    blocked_limit = f.state == "blocked" and f.blocked_reason == task_states.REASON
    live_limit = (f.lead_run is not None and f.lead_run.state == "limited") or (
        f.reviewer_run is not None and f.reviewer_run.state == "limited")
    if not (blocked_limit or live_limit):
        return None
    who = limit_who(f.limit_can_resume, f.limit_resets_at, at)
    name = f.limit_name or (f.lead_run.provider_name if f.lead_run else None) or "Agent"
    since = f.limit_seen_at or (f.lead_run.last_event_at if f.lead_run else None)
    return _make(
        "usage_limit", who,
        limit_text(name, f.limit_until),
        say("Nothing resumes on its own: resume after the reset, or relaunch on another account."),
        command=f"swfactory task resume {f.id}" if who == "person" else None,
        since=since,
    )


def _rule_blocked(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    is_design_changed = (f.state == "blocked" and f.blocked_reason == task_states.DESIGN_CHANGED) or (
        f.state in ("in_progress", "in_review", "interrupted", "blocked") and not f.approved
        and f.blocked_reason != task_states.DESIGN_CHANGE_REQUESTED)
    if is_design_changed:
        return _make(
            "design_changed", "person",
            say("The design changed."),
            say("Approve it again; the task continues."),
            command=f"swfactory design approve {f.change}",
            since=f.entered_at,
            refs=[{"type": "change", "id": f.change}],
        )
    if f.state != "blocked":
        return None
    if f.blocked_reason == task_states.DESIGN_CHANGE_REQUESTED:
        who: Who = "agent" if f.designer_busy else "person"
        return _make(
            "design_change_requested", who,
            say("Waiting for the design change."),
            say("Approve the new design when it is ready."),
            command=f"swfactory design approve {f.change}" if who == "person" else None,
            since=f.entered_at,
            refs=[{"type": "change", "id": f.change}],
        )
    if f.blocked_reason == task_states.PAUSED:
        return _make(
            "paused", "person",
            say("Paused by you."),
            say("Continue in its terminal, or unblock."),
            command=f"swfactory task unblock {f.id}",
            since=f.entered_at,
        )
    if f.blocked_reason == task_states.REVIEW_NOT_CONVERGING:
        return _make(
            "review_stuck", "person",
            say("The review keeps finding problems after several rounds."),
            say("Decide: continue, set aside, or change the design."),
            command=f"swfactory task unblock {f.id}",
            since=f.entered_at,
        )
    reason = clean_param(f.blocked_reason or "blocked")
    next_msg = (say("Suggested: {suggestion}.", suggestion=clean_param(f.blocked_suggestion))
                if f.blocked_suggestion else say("Decide how to go on."))
    return _make(
        "blocked", "person",
        say("Stopped: {reason}", reason=reason),
        next_msg,
        command=f"swfactory task unblock {f.id}",
        since=f.entered_at,
    )


def _rule_to_merge(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if f.state != "to_merge":
        return None
    if f.pr_number is not None and f.pr_closed:
        return _make(
            "pr_closed", "person",
            say("PR #{n} was closed without merging.", n=f.pr_number),
            say("Reopen it, or request changes."),
            refs=[{"type": "pr", "id": str(f.pr_number)}],
        )
    if attn := _run_attention(f.reviewer_run, f.id, allow_ended_error=False):
        return attn
    if f.review_status in task_states.UNFINISHED_RUNS:
        return _make(
            "incoming_review_running", "agent",
            say("Reviewing the code that came in."),
            say("Then publish."),
            since=f.review_requested_at,
        )
    if f.review_status == "failed":
        return _make(
            "incoming_findings", "person",
            say("The review of what came in found problems."),
            say("Request changes, or merge yourself."),
            command=f"swfactory task rework {f.id}",
            since=f.review_completed_at,
        )
    if f.review_status in ("stale", "missing") and f.ci_state not in ("failed", "pending"):  # CI first
        return _make(
            "incoming_review_needed", "person",
            say("New code came in that nobody reviewed."),
            say("Publish again to review it."),
            command=f"swfactory task publish {f.id}",
        )
    if f.review_status == "reviewer_ended":
        cmd = (f"swfactory task review-cancel {f.id} --review {f.review_id}"
               if f.review_id else f"swfactory task publish {f.id}")
        return _make("reviewer_ended", "person", _reviewer_ended_text(f), say("Request another review."),
                     command=cmd, since=f.reviewer_ended_at)
    if chk := _checks_rule(f):
        return chk
    if f.landing_since is not None:
        return _make(
            "merging", "factory",
            say("Being merged now."),
            say("It moves to Done."),
            since=f.landing_since,
        )
    if f.pr_number is not None and f.ci_state == "failed":
        return _make(
            "ci_failed", "person",
            say("PR #{n}: CI failed.", n=f.pr_number),
            say("Request changes. Do not merge it."),
            command=f"swfactory task rework {f.id}",
            refs=[{"type": "pr", "id": str(f.pr_number)}],
        )
    if f.pr_number is not None and f.ci_state == "pending":
        return _make(
            "ci_running", "ci",
            say("PR #{n}: CI is still running.", n=f.pr_number),
            say("Merge when it passes."),
            since=f.published_at,
            refs=[{"type": "pr", "id": str(f.pr_number)}],
        )
    if f.pr_number is not None and f.ci_error is not None:
        reason = clean_param(f.ci_error)
        said = say("PR #{n}: CI could not be read: {reason}", n=f.pr_number, reason=reason)
        return _make("ci_unreadable", "person", said, say("Fix gh, or check yourself."),
                     refs=[{"type": "pr", "id": str(f.pr_number)}])
    if f.pr_number is not None and f.scanning_blocked_count > 0:
        return _make(
            "scanning_blocked", "person",
            say("{count} new code scanning alert(s) on PR #{n}.",
                count=f.scanning_blocked_count, n=f.pr_number),
            say("Fix or dismiss them on GitHub."),
            refs=[{"type": "pr", "id": str(f.pr_number)}],
        )
    if f.scanning_pending:
        return _make(
            "scanning_pending", "ci",
            say("Code scanning has not finished."),
            say("Wait, then publish again."),
            since=f.published_at,
        )
    if f.merge_failed is not None:
        return _make(
            "merge_failed", "person", dict(f.merge_failed), say("Fix what it says, then ask to merge again."),
            command=f"swfactory task merge {f.id}", since=f.merge_failed.get("at"),
        )
    if f.unpublished:
        return _make(
            "not_published", "person",
            say("Finished, not published."),
            say("Publish it."),
            command=f"swfactory task publish {f.id}",
            since=f.entered_at,
        )
    if f.published_at is not None and f.pr_number is None:
        return _make(
            "pushed_no_pr", "person",
            say("Branch pushed, no pull request."),
            say("Open a PR, or merge into {base}.", base=f.base_branch),
            since=f.published_at,
        )
    if f.merge_wait_error is not None:
        return _make(
            "merge_unchecked", "person",
            say("Cannot check GitHub for the merge: {error}", error=clean_param(f.merge_wait_error)),
            say("Fix gh, or check yourself."),
            since=f.merge_wait_checked_at,
        )
    if f.pr_number is not None:
        next_msg = say("Review and merge it, or request changes.")
        return _make(
            "ready_to_merge", "person",
            say("Ready to merge: PR #{n}.", n=f.pr_number),
            next_msg,
            since=f.published_at,
            refs=[{"type": "pr", "id": str(f.pr_number)}],
            partial=not f.ci_checked,
        )
    return _make(
        "finished", "person",
        say("Finished."),
        say("Publish or merge it."),
        command=f"swfactory task publish {f.id}",
        since=f.entered_at,
    )


def _rule_active_runs(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if attn := _run_attention(f.lead_run, f.id, allow_ended_error=True):
        return attn
    if attn := _run_attention(f.reviewer_run, f.id, allow_ended_error=False):
        return attn
    if f.state == "interrupted" or f.liveness == "finished" or (
            f.lead_run is not None and f.lead_run.liveness == "finished"):
        has_session = bool(f.lead_run and f.lead_run.has_session)
        return _make(
            "agent_closed", "person",
            why_steps.closed_says(f.state, f.review_status),
            say("Resume it.") if has_session else say("Recover it with a new agent."),
            command=f"swfactory task resume {f.id}" if has_session else f"swfactory task recover {f.id}",
            since=f.lead_run.ended_at if f.lead_run else None,
        )
    return None


def _rule_approvals_and_checks(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if f.sensitive_waiting:
        return _make(
            "category_approval", "person",
            say("Waits for your approval of '{category}'.", category=clean_param(f.sensitive_waiting)),
            say("Review the files and approve."),
            command=f"swfactory task approve-category {f.id} {f.sensitive_waiting}",
            refs=[{"type": "category", "id": f.sensitive_waiting}],
        )
    if f.sensitive_expired:
        return _make(
            "approval_expired", "person",
            say("Your approval of '{category}' expired.", category=clean_param(f.sensitive_expired)),
            say("Approve again."),
            command=f"swfactory task approve-category {f.id} {f.sensitive_expired}",
            refs=[{"type": "category", "id": f.sensitive_expired}],
        )
    if chk := _checks_rule(f):
        return chk
    if f.pause_requested_at:
        return _make(
            "pause_requested", "agent",
            say("You asked to pause."),
            say("It stops at its next checkpoint."),
            since=f.pause_requested_at,
        )
    return None


def _reviewer_ended_text(f: TaskFacts) -> dict[str, Any]:
    if f.reviewer_run is not None and f.reviewer_run.end_reason == "launch_failed":
        return say("The reviewer's window never opened.")
    return say("The reviewer ended without a result.")


def _rule_review_and_work(f: TaskFacts, at: str, visited: frozenset[str]) -> Why | None:
    if f.review_status in task_states.UNFINISHED_RUNS:
        return _make(
            "review_running", "agent",
            say("Review running (round {n}).", n=f.review_round),
            say("The agent fixes findings or finishes."),
            since=f.review_requested_at,
        )
    lead_working = _lead_working(f)
    if f.review_status == "reviewer_ended":
        who: Who = "agent" if lead_working else "person"
        cmd = (f"swfactory task review-cancel {f.id} --review {f.review_id}"
               if f.review_id and who == "person" else None)
        return _make("reviewer_ended", who, _reviewer_ended_text(f), say("Request another review."),
                     command=cmd, since=f.reviewer_ended_at)
    if f.review_status == "failed":
        if lead_working:
            return _make(
                "fixing_findings", "agent",
                say("Fixing review findings."),
                say("Then another review."),
                since=f.review_completed_at,
            )
        return _make(
            "findings_unattended", "person",
            say("The review found problems and no agent is working on them."),
            say("Open its terminal, or resume."),
            command=f"swfactory task resume {f.id}",
            since=f.review_completed_at,
        )
    rev_busy = (f.reviewer_run is not None and f.reviewer_run.liveness == "alive"
                and f.reviewer_run.state in ("starting", "working", "asking", "waiting"))
    if (f.lead_run is not None and f.lead_run.liveness == "alive"
            and f.lead_run.state == "idle" and not f.lead_run.subagent_running and not rev_busy):
        return _make(
            "agent_idle", "person",
            say("The agent is stopped, waiting for you."),
            say("Look at its terminal."),
            since=f.lead_run.last_event_at,
        )
    if f.checks_failed:
        who = "agent" if lead_working else "person"
        checks = clean_param(", ".join(f.checks_failed))
        return _make(
            "checks_failed", who,
            say("Local checks failed: {checks}.", checks=checks),
            say("Fix, then verify again."),
            since=f.checks_failed_at,
        )
    if f.rework_round is not None:
        cp_dt = parse_time(f.checkpoint_at)
        rw_dt = parse_time(f.rework_at)
        if cp_dt is None or rw_dt is None or rw_dt > cp_dt:
            return _make(
                "changes_requested", "agent",
                say("Working on your changes (round {n}).", n=f.rework_round),
                say("Then checks and review again."),
                since=f.rework_at,
            )
    if f.lead_run is not None and f.lead_run.liveness == "alive" and f.lead_run.state == "starting":
        return _make(
            "agent_starting", "factory",
            say("The agent is starting."),
            say("It begins soon."),
            since=f.lead_run.created_at,
        )
    if lead_working:
        since = f.checkpoint_at or f.attempt_started_at
        mins = _minutes_between(since, at)
        if mins is not None and mins > QUIET_MINUTES:
            return _make(
                "working_quiet", "agent",
                say("Working; no news for {minutes} min.", minutes=mins),
                say("Look at its terminal if unsure."),
                since=since,
            )
        next_msg = (say("{next}", next=clean_param(f.checkpoint_next))
                    if f.checkpoint_next and clean_param(f.checkpoint_next)
                    else say("Checks, review, finish."))
        return _make(
            "working", "agent",
            say("The agent is working."),
            next_msg,
            since=since,
        )
    if f.liveness == "unknown" or f.lead_run is None:
        return _make(
            "agent_unknown", "person",
            say("Cannot tell if its agent runs."),
            say("Check its terminal, or recover."),
            command=f"swfactory task recover {f.id}",
        )
    return None


TaskRule = Callable[[TaskFacts, str, frozenset[str]], Why | None]

TASK_RULES: tuple[TaskRule, ...] = (
    _rule_start_failed,
    _rule_pilot_held,
    _rule_starting,
    _rule_done,
    _rule_pending_ready,
    _rule_workspace_missing,
    _rule_usage_limit,
    _rule_blocked,
    _rule_to_merge,
    _rule_active_runs,
    _rule_approvals_and_checks,
    _rule_review_and_work,
)


def _explain_task(f: TaskFacts, at: str, visited: frozenset[str],
                  *, start_after: TaskRule | None = None) -> Why:
    rules = TASK_RULES[TASK_RULES.index(start_after) + 1:] if start_after is not None else TASK_RULES
    for rule in rules:
        if result := rule(f, at, visited):
            return result
    return _make("unknown", "nobody", say("No reason recorded."), say("Run status."))


def explain_task(f: TaskFacts, at: str) -> Why:
    """First matching explanation for a task, deterministic for `(f, at)`."""
    return _explain_task(f, at, frozenset())
