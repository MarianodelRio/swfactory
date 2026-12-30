"""One engine for a card: from its `why` and the mode to its state word, cause, button and notice.

`TABLE` has one row per `why` code. A card notifies when a button for the person appears, or when it is
Stopped: always if its terminal does not show the cause, otherwise only in Autopilot.
"""

from __future__ import annotations

from typing import Literal, NamedTuple, TypedDict

from swfactory.core.languages import BoardMsg, Said, say
from swfactory.domain.why_base import Why

Kind = Literal["task", "change", "idea"]
Button = Literal["design", "approve", "start", "approve_category", "merge"]


class Card(TypedDict):
    state: str
    state_msg: BoardMsg
    cause: str | None
    cause_msg: BoardMsg | None
    button: Button | None
    notify: bool


class Row(NamedTuple):
    state: str
    button: Button | None = None
    notify: Literal["never", "autopilot", "always"] = "never"


STOPPED = "Stopped"
WAITS = "Waits for {name}"
# The state words, each said literally so the board's catalogs are checked to have them.
_WORDS = {word["text"]: word for word in (
    say("Idea"), say("Designing"), say("Design ready"), say("To do"), say("Working"), say("Verifying"),
    say("Reviewing"), say("Waiting for CI"), say("Merging"), say("Category approval"), say("Ready to merge"),
    say("Stopped"), say("Done"),
)}
_TERMINAL = Row(STOPPED, notify="autopilot")  # its terminal says what is wrong
_HIDDEN = Row(STOPPED, notify="always")  # no terminal says it
_WORKING = Row("Working")
_DESIGNING = Row("Designing")
_REVIEWING = Row("Reviewing")
_DONE = Row("Done")
_MERGE = Row("Ready to merge", "merge", "always")
_APPROVE = Row("Design ready", "approve", "always")
_CATEGORY = Row("Category approval", "approve_category", "always")
_CI = Row("Waiting for CI")
_WAITS = Row(WAITS)

TABLE: dict[str, Row] = {
    # tasks
    "start_failed": _HIDDEN,
    "pilot_held": _HIDDEN,
    "starting": _WORKING,
    "merged_cleanup": _DONE,
    "done": _DONE,
    "design_not_approved": _WAITS,
    "waiting_dependency": _WAITS,
    "not_queued": Row("To do"),
    "ready_to_start": Row("To do", "start"),
    "workspace_missing": _HIDDEN,
    "usage_limit": _HIDDEN,  # nothing resumes on its own once the reset passed
    "design_changed": _APPROVE,
    "design_change_requested": _TERMINAL,
    "paused": Row(STOPPED),  # the person did it
    "review_stuck": _HIDDEN,
    "blocked": _TERMINAL,
    "setup_failed": _HIDDEN,
    "account_error": _HIDDEN,
    "agent_asks": _TERMINAL,
    "agent_permission": _TERMINAL,
    "agent_unstarted": _HIDDEN,  # no terminal was opened
    "agent_error": _TERMINAL,
    "pr_closed": _HIDDEN,
    "agent_closed": _HIDDEN,
    "category_approval": _CATEGORY,
    "approval_expired": _CATEGORY,
    "checks_queued": Row("Verifying"),
    "checks_running": Row("Verifying"),
    "pause_requested": _WORKING,
    "review_running": _REVIEWING,
    "reviewer_ended": _HIDDEN,
    "fixing_findings": _WORKING,
    "findings_unattended": _HIDDEN,
    "agent_idle": _TERMINAL,
    "checks_failed": _HIDDEN,
    "changes_requested": _WORKING,
    "agent_starting": _WORKING,
    "working_quiet": _WORKING,
    "working": _WORKING,
    "agent_unknown": _TERMINAL,
    "incoming_review_running": _REVIEWING,
    "incoming_findings": _HIDDEN,
    "incoming_review_needed": _MERGE,
    "merging": Row("Merging"),
    "ci_failed": _HIDDEN,
    "ci_running": _CI,
    "ci_unreadable": _CI,  # a passing network failure: it says why, nobody is called
    "scanning_blocked": _HIDDEN,
    "scanning_pending": _CI,
    "merge_failed": _HIDDEN,
    "not_published": _MERGE,
    "pushed_no_pr": _MERGE,
    "merge_unchecked": _HIDDEN,
    "ready_to_merge": _MERGE,
    "finished": _MERGE,
    "unknown": _TERMINAL,
    # changes and ideas
    "idea_new": Row("Idea", "design"),
    "change_rejected": _DONE,
    "change_done": _DONE,
    "designer_asks": _TERMINAL,
    "designer_permission": _TERMINAL,
    "designer_unstarted": _HIDDEN,
    "designer_error": _TERMINAL,
    "designer_idle": _TERMINAL,
    "designer_limit": _HIDDEN,
    "designer_closed": _HIDDEN,
    "designing": _DESIGNING,
    "critique_running": _REVIEWING,
    "awaiting_approval": _APPROVE,
    "tasks_need_you": _WORKING,  # their own cards say it
    "tasks_moving": _WORKING,
    "tasks_waiting": Row("To do"),
}

# Where a kind of card reads a code differently.
_BY_KIND: dict[tuple[Kind, str], Row] = {
    ("task", "design_changed"): Row("Design ready"),  # its change's card carries the button and the notice
    ("idea", "designer_closed"): Row("Idea", "design", "always"),
    ("idea", "unknown"): Row("Idea", "design"),
    ("change", "unknown"): Row("To do"),
}

# Codes that nobody has to act on while `why.who` is not the person.
_NOT_THE_PERSON: dict[str, Row] = {
    "usage_limit": _WAITS,
    "designer_limit": _WAITS,
    "design_change_requested": _DESIGNING,
    "reviewer_ended": _REVIEWING,
    "checks_failed": _WORKING,
}


def _awaited(why: Why) -> str:
    """What a waiting card waits for: the usage limit's provider and time, or the task or change."""
    params = why["msg"].get("params") or {}
    if name := params.get("name"):
        return " ".join(str(part) for part in (name, params.get("until")) if part)
    return why["refs"][0]["id"] if why["refs"] else "…"


def card(why: Why, mode: str, kind: Kind, *, merge_requested: bool = False,
         engine_fixes_ci: bool = False, lead_fixes_ci: bool = False) -> Card:
    """The card of a task, change or idea that reads `why`, in `mode` (`copilot` or `autopilot`)."""
    code, autopilot = why["code"], mode == "autopilot"
    row = _BY_KIND.get((kind, code)) or TABLE[code]
    if why["who"] != "person":
        row = _NOT_THE_PERSON.get(code, row)
    cause: Said | None = None
    if row.button == "merge" and (autopilot or merge_requested):
        row, cause = Row("Merging"), say("The factory merges it when CI and reviews pass.")
    elif code in ("ci_failed", "changes_requested") and lead_fixes_ci:
        row, cause = _WORKING, say("The lead fixes the CI.")
    elif code == "ci_failed" and autopilot and engine_fixes_ci:
        row, cause = _WORKING, say("Autopilot fixes the CI.")
    elif row.state == STOPPED or code in ("usage_limit", "designer_limit", "change_rejected", "ci_unreadable"):
        cause = {"text": why["text"], "msg": why["msg"]}
    state = say("Waits for {name}", name=_awaited(why)) if row.state == WAITS else _WORDS[row.state]
    return {
        "state": state["text"],
        "state_msg": state["msg"],
        "cause": cause["text"] if cause else None,
        "cause_msg": cause["msg"] if cause else None,
        "button": None if row.button == "start" and autopilot else row.button,
        "notify": row.notify == "always" or (row.notify == "autopilot" and autopilot),
    }
