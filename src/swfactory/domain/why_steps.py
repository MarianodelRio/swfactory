"""Which `why` codes are steps of the same situation, for what the Pilot remembers between ticks, and what
a `why` says about the step a task is at."""

from __future__ import annotations

from typing import Any

from swfactory.core.languages import say

# A finished task goes back and forth between these while it is being merged. `ci_failed` is not one of
# them: a red CI is news, and the automatic fix must see it.
MERGE_STEPS = frozenset({
    "checks_queued",
    "checks_running",
    "ci_running",
    "scanning_pending",
    "ready_to_merge",
    "merging",
    "merge_unchecked",
    "finished",
    "not_published",
    "pushed_no_pr",
    "incoming_review_running",
    "incoming_review_needed",
})


def closed_says(state: str, review_status: str | None) -> dict[str, Any]:
    """What `agent_closed` says: a review that ended with no agent left to act on it is told first."""
    if state == "in_review" and review_status == "passed":
        return say("The review passed and no agent is working on it.")
    if state == "in_review" and review_status == "failed":
        return say("The review found problems and no agent is working on them.")
    return say("Its agent stopped before finishing.")


def same_step(action: str | None, before: object, now: str | None) -> bool:
    """Whether a try or a hold of `action`, recorded when the task read `before`, still applies at `now`."""
    return before == now or (action == "merge" and before in MERGE_STEPS and now in MERGE_STEPS)
