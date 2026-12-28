"""Attention items (what the person has to do) for tasks, changes, and designers."""

from __future__ import annotations

from typing import Any

from swfactory.adapters import names
from swfactory.app import activity
from swfactory.core.languages import say
from swfactory.domain import limit_text, task_states


def _approval_attention(row: dict[str, Any]) -> dict[str, Any] | None:
    """An approval that expired, or a sensitive category the lead waits for the person to approve.
    A task that merely touches a category while its agent works only carries a quiet tag."""
    found = row.get("sensitive") or []
    for item in found:
        if item["state"] == "outdated":
            files = ", ".join(item["changed"] or item["files"])
            return {"kind": "approval_expired", **say("Approval expired: {files} changed", files=files)}
    if row.get("approval_waiting"):
        for item in found:
            if item["state"] == "needed":
                files = ", ".join(item["files"])
                return {"kind": "category_approval",
                        **say("Approve '{category}' to continue: {files}",
                              category=item["category"], files=files)}
    return None


def _row_needs(row: dict[str, Any], needs: dict[str, Any] | None) -> dict[str, Any] | None:
    if needs is not None:
        return needs
    needing = activity.needing(row.get("runs") or [])
    return activity.needs_say(needing) if needing else None


def attention(
    row: dict[str, Any],
    *,
    needs: dict[str, Any] | None = None,
    account_error: dict[str, Any] | None = None,
    published: bool = False,
) -> dict[str, Any] | None:
    """What the person has to do for this task, if anything: its kind and the words to show."""
    state, reason = row["state"], str(row.get("reason") or "")
    pull_request = row.get("pull_request") or {}
    if row.get("start_failed"):
        fail_reason = row["start_failed"]["reason"]
        return {"kind": "start_failed", **say("Did not start: {reason}", reason=fail_reason)}
    if row["broken_link"]:
        return {"kind": "workspace_missing",
                **say("Its workspace folder is gone: recover it with /factory-status")}
    if row.get("needs_you") and row["liveness"] == "finished":  # a setup that failed: its agent never started
        if said := _row_needs(row, needs):
            return {"kind": "needs_you", **said}
        return {"kind": "needs_you", "text": row["needs_text"]}
    if state == "blocked":
        if reason == task_states.REASON:
            return {"kind": reason, **limit_text.describe_say(row.get("limit"), labels=names.NAMES)}
        if reason == task_states.DESIGN_CHANGED:
            return {"kind": "design_changed", **say("The design changed: approve it again to continue")}
        if reason == "design_change_requested":
            return {"kind": "design_change_requested", **say("Waiting for the design change")}
        if reason == task_states.PAUSED:
            return {"kind": "paused", **say("Paused by you: continue in its terminal")}
        if reason == task_states.REVIEW_NOT_CONVERGING:
            return {"kind": "review_stuck", **say("Its reviews do not converge: decide how to go on")}
        att = {"kind": "blocked", **say("Stopped: {reason}", reason=reason)}
        if suggestion := row.get("blocked_suggestion"):
            att["suggestion"] = str(suggestion)
        return att
    if row.get("account_error"):
        if account_error is not None:
            return {"kind": "agent_account", **account_error}
        return {"kind": "agent_account", "text": row["account_error"]}
    if state == "interrupted":
        return {"kind": "interrupted", **say("Its lead agent stopped before finishing")}
    if row["liveness"] == "finished":
        return {"kind": "lead_closed", **say("Its lead agent's terminal is closed")}
    if row["design_changed"]:
        return {"kind": "design_changed", **say("The design changed: approve it again to continue")}
    if found := _approval_attention(row):
        return found
    if row.get("needs_you"):
        kind = ("agent_account"
                if any(r.get("kind") == "agent" and r.get("state") == "error" and r.get("error_kind") == "account"
                       for r in row.get("runs") or ())
                else "needs_you")
        if said := _row_needs(row, needs):
            return {"kind": kind, **said}
        return {"kind": kind, "text": row["needs_text"]}
    if state in ("in_progress", "in_review") and not row.get("verify_lock") and not row.get("starting"):
        runs_list = row.get("runs") or ()
        lead = next((r for r in runs_list if r.get("kind") == "agent" and r.get("role") == "lead"), None)
        busy = any((r.get("kind") == "agent" and r.get("role") == "reviewer"
                    and r.get("active") and r.get("state") in ("working", "starting"))
                   or (r.get("kind") == "subagent" and r.get("state") == "running")
                   for r in runs_list)
        if lead and lead.get("active") and lead.get("state") == "idle" and not busy:
            return {"kind": "agent_stopped", **say("Stopped without finishing: see its terminal")}
    if state == "to_merge":
        if pull_request.get("closed"):
            number = pull_request.get("number")
            return {"kind": "pr_closed", **say("PR #{number} was closed without merging", number=number)}
        rev_status = (row.get("review_status") or {}).get("review")
        if rev_status == "failed":
            return {"kind": "review_findings", **say("The review of what came in found problems")}
        if rev_status == "reviewer_ended":
            return {"kind": "reviewer_ended", **say("The reviewer ended without a result")}
        if rev_status in (*task_states.UNFINISHED_RUNS, "pending"):
            return None
        status = (row.get("ci") or {}).get("status")
        if status == "failed":
            if row.get("ci_fix"):
                return {"kind": "ci_failed", **say("CI failed again after one automatic fix")}
            number = pull_request.get("number")
            return {"kind": "ci_failed", **say("PR #{number}: CI failed, do not merge it", number=number)}
        if status == "pending":
            return None
        scanning = row.get("code_scanning") or {}
        if scanning.get("blocked"):
            count = scanning["count"]
            number = pull_request.get("number")
            return {"kind": "code_scanning_blocked",
                    **say("Auto-merge stopped: {count} new code scanning alert on PR #{number}",
                          count=count, number=number)}
        if pull_request.get("number"):
            number = pull_request["number"]
            return {"kind": "ready_to_merge", **say("Ready to merge: review PR #{number}", number=number)}
        if row.get("verify_lock"):  # not finished while a verify runs or waits
            return None
        if row.get("unpublished"):
            return {"kind": "unpublished", **say("Not published")}
        if published or row.get("published_at"):
            return {"kind": "ready_to_merge", **say("Branch pushed, no pull request.")}
        return {"kind": "ready_to_merge", **say("Finished: publish it")}
    return None


def designer_asks(agent: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a live designer needs from the person (a question, a permission, a limit), else None."""
    needs = activity.needing([agent]) if agent else None
    if not needs:
        return None
    return {"kind": "needs_you", **activity.needs_say(needs, "The designer")}


def designer_busy(agent: dict[str, Any] | None) -> bool:
    """True when a live designer is working, starting, or waiting on an open subagent."""
    return bool(
        agent and agent.get("active")
        and (agent.get("state") in ("starting", "working") or agent.get("subagent_running"))
    )


def designer_stopped(agent: dict[str, Any] | None) -> dict[str, Any] | None:
    """A live designer that ended its turn without asking anything or waiting on a subagent."""
    if agent and agent.get("active") and agent.get("state") == "idle" and not agent.get("subagent_running"):
        return {"kind": "agent_stopped", **say("The designer is waiting for you")}
    return None


def change_attention(change: dict[str, Any], designer: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the person has to do for this change: answer its designer, or approve its design."""
    phase = change["phase"]
    if phase in ("done", "rejected"):
        return None
    if phase in ("approved", "in_development") and not change.get("revising"):
        if designer and designer.get("active") and designer.get("state") == "waiting":
            return designer_asks(designer)
        return None
    if asks := designer_asks(designer):
        return asks
    if phase == "awaiting_approval":
        if change.get("revising") or designer_busy(designer):
            return None
        critique = change.get("critique") or {}
        if critique.get("status") == "running":  # it cannot be approved yet
            return None
        if change["reapproval"]:
            return {"kind": "design_changed", **say("The design changed: read it and approve it again")}
        if critique.get("blockers"):
            count = len(critique["blockers"])
            return {"kind": "design_ready",
                    **say("The design is ready, but its review found {count} blocker", count=count)}
        return {"kind": "design_ready", **say("The design is ready: read it and approve it")}
    if (phase == "in_design"
            and (change.get("critique") or {}).get("status") != "running"
            and not change.get("revising")):
        return designer_stopped(designer)
    return None
