"""Attention items (what the person has to do) for tasks, changes, and designers."""

from __future__ import annotations

from typing import Any

from swfactory import activity, limit_text, names, task_states


def _approval_attention(row: dict[str, Any]) -> dict[str, str] | None:
    """An approval that expired, or a sensitive category the lead waits for the person to approve.
    A task that merely touches a category while its agent works only carries a quiet tag."""
    found = row.get("sensitive") or []
    for item in found:
        if item["state"] == "outdated":
            return {"kind": "approval_expired",
                    "text": f"Approval expired: {', '.join(item['changed'] or item['files'])} changed"}
    if row.get("approval_waiting"):
        for item in found:
            if item["state"] == "needed":
                return {"kind": "category_approval",
                        "text": f"Approve '{item['category']}' to continue: {', '.join(item['files'])}"}
    return None


def attention(row: dict[str, Any]) -> dict[str, str] | None:
    """What the person has to do for this task, if anything: its kind and the words to show."""
    state, reason = row["state"], str(row.get("reason") or "")
    pull_request = row.get("pull_request") or {}
    if row.get("start_failed"):
        return {"kind": "start_failed", "text": f"Did not start: {row['start_failed']['reason']}"}
    if row["broken_link"]:
        return {"kind": "workspace_missing", "text": "Its workspace folder is gone: recover it with /factory-status"}
    if row.get("needs_you") and row["liveness"] == "finished":  # a setup that failed: its agent never started
        return {"kind": "needs_you", "text": row["needs_text"]}
    if state == "blocked":
        if reason == task_states.REASON:
            return {"kind": reason, "text": limit_text.describe(row.get("limit"), labels=names.NAMES)}
        if reason == task_states.DESIGN_CHANGED:
            return {"kind": "design_changed", "text": "The design changed: approve it again to continue"}
        if reason == "design_change_requested":
            return {"kind": "design_change_requested", "text": "Waiting for the design change"}
        if reason == task_states.PAUSED:
            return {"kind": "paused", "text": "Paused by you: continue in its terminal"}
        if reason == task_states.REVIEW_NOT_CONVERGING:
            return {"kind": "review_stuck", "text": "Its reviews do not converge: decide how to go on"}
        att: dict[str, str] = {"kind": "blocked", "text": f"Stopped: {reason}"}
        if suggestion := row.get("blocked_suggestion"):
            att["suggestion"] = str(suggestion)
        return att
    if row.get("account_error"):
        return {"kind": "agent_account", "text": row["account_error"]}
    if state == "interrupted":
        return {"kind": "interrupted",
                "text": "Its lead agent stopped before finishing"}
    if row["liveness"] == "finished":
        return {"kind": "lead_closed", "text": "Its lead agent's terminal is closed"}
    if row["design_changed"]:
        return {"kind": "design_changed", "text": "The design changed: approve it again to continue"}
    if found := _approval_attention(row):
        return found
    if row.get("needs_you"):
        if any(r.get("kind") == "agent" and r.get("state") == "error" and r.get("error_kind") == "account"
               for r in row.get("runs") or ()):
            return {"kind": "agent_account", "text": row["needs_text"]}
        return {"kind": "needs_you", "text": row["needs_text"]}
    if state in ("in_progress", "in_review") and not row.get("verify_lock") and not row.get("starting"):
        runs_list = row.get("runs") or ()
        lead = next((r for r in runs_list if r.get("kind") == "agent" and r.get("role") == "lead"), None)
        busy = any((r.get("kind") == "agent" and r.get("role") == "reviewer"
                    and r.get("active") and r.get("state") in ("working", "starting"))
                   or (r.get("kind") == "subagent" and r.get("state") == "running")
                   for r in runs_list)
        if lead and lead.get("active") and lead.get("state") == "idle" and not busy:
            return {"kind": "agent_stopped", "text": "Stopped without finishing: see its terminal"}
    if state == "to_merge":
        if pull_request.get("closed"):
            return {"kind": "pr_closed", "text": f"PR #{pull_request.get('number')} was closed without merging"}
        status = (row.get("ci") or {}).get("status")
        if status == "failed":
            return {"kind": "ci_failed", "text": f"PR #{pull_request.get('number')}: CI failed, do not merge it"}
        if status == "pending":
            return None
        scanning = row.get("code_scanning") or {}
        if scanning.get("blocked"):
            count = scanning["count"]
            return {"kind": "code_scanning_blocked",
                    "text": f"Auto-merge stopped: {count} new code scanning alert{'s' if count != 1 else ''} "
                            f"on PR #{pull_request.get('number')}"}
        if pull_request.get("number"):
            return {"kind": "ready_to_merge", "text": f"Ready to merge: review PR #{pull_request['number']}"}
        if row.get("verify_lock"):  # not finished while a verify runs or waits
            return None
        if row.get("unpublished"):
            return {"kind": "unpublished", "text": "Not published"}
        return {"kind": "ready_to_merge", "text": f"Finished: {row.get('next_step') or 'publish it'}"}
    return None


def designer_asks(agent: dict[str, Any] | None) -> dict[str, str] | None:
    """What a live designer needs from the person (a question, a permission, a limit), else None."""
    needs = activity.needing([agent]) if agent else None
    return {"kind": "needs_you", "text": activity.needs_words(needs, "The designer")} if needs else None


def designer_stopped(agent: dict[str, Any] | None) -> dict[str, str] | None:
    """A live designer that ended its turn without asking anything."""
    if agent and agent.get("active") and agent.get("state") == "idle":
        return {"kind": "agent_stopped", "text": "The designer is waiting for you"}
    return None


def change_attention(change: dict[str, Any], designer: dict[str, Any] | None) -> dict[str, str] | None:
    """What the person has to do for this change: answer its designer, or approve its design."""
    if change["phase"] not in ("done", "rejected") and (asks := designer_asks(designer)):
        return asks
    if change["phase"] == "awaiting_approval":
        if change.get("revising"):  # its designer is at work on the person's request: nothing to do yet
            return None
        if change["reapproval"]:
            return {"kind": "design_changed", "text": "The design changed: read it and approve it again"}
        critique = change.get("critique") or {}
        if critique.get("status") == "running":
            return {"kind": "design_ready", "text": "The design is ready, but its review is still running"}
        if critique.get("blockers"):
            count = len(critique["blockers"])
            return {"kind": "design_ready",
                    "text": f"The design is ready, but its review found {count} blocker{'' if count == 1 else 's'}"}
        return {"kind": "design_ready", "text": "The design is ready: read it and approve it"}
    if (change["phase"] == "in_design"
            and (change.get("critique") or {}).get("status") != "running"
            and not change.get("revising")):
        return designer_stopped(designer)
    return None
