"""Which `why` codes are steps of the same situation, for what the Pilot remembers between ticks."""

from __future__ import annotations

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


def same_step(action: str | None, before: object, now: str | None) -> bool:
    """Whether a try or a hold of `action`, recorded when the task read `before`, still applies at `now`."""
    return before == now or (action == "merge" and before in MERGE_STEPS and now in MERGE_STEPS)
