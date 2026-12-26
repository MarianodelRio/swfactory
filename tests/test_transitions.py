import pytest

from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain.task_states import DESIGN_CHANGED, PAUSED, REVIEW_NOT_CONVERGING, transition
from swfactory.store.state import empty_state


def task(state, **fields):
    data = empty_state("CHG-0001-01")
    data["state"] = state
    data.update(fields)
    return data


# One row per allowed transition (TRANSITIONS): (from, action, to).
ALLOWED = [
    ("ready", "claim", "in_progress"),
    ("interrupted", "recover", "in_progress"),
    ("in_progress", "recover", "in_progress"),
    ("in_progress", "submit", "in_review"),
    ("in_progress", "finish", "to_merge"),
    ("in_review", "finish", "to_merge"),
    ("to_merge", "merged", "done"),
    ("to_merge", "rework", "in_progress"),
    ("done", "unmerged", "to_merge"),
    ("in_progress", "block", "blocked"),
    ("in_review", "block", "blocked"),
    ("interrupted", "block", "blocked"),
    ("in_progress", "interrupt", "interrupted"),
    ("in_review", "interrupt", "interrupted"),
    ("in_review", "recover", "in_progress"),
    ("blocked", "recover", "in_progress"),
]


@pytest.mark.parametrize(("current", "action", "expected"), ALLOWED)
def test_allowed_transitions(current, action, expected):
    stored = None if current == "ready" else current
    result = transition(task(stored), action, current=current, reason="why")
    assert result["state"] == expected


@pytest.mark.parametrize("current", ["pending", "ready", "in_progress", "in_review", "to_merge", "done",
                                     "blocked", "interrupted"])
@pytest.mark.parametrize("action", ["claim", "recover", "submit", "finish", "block", "unblock",
                                    "reapprove", "interrupt", "rework"])
def test_illegal_transitions_are_rejected(current, action):
    allowed = {(c, a) for c, a, _ in ALLOWED} | {("blocked", "unblock"), ("blocked", "reapprove")}
    if (current, action) in allowed:
        return
    with pytest.raises(FactoryError) as exc:
        transition(task(current, blocked_reason="x", blocked_from="in_progress"), action, current=current,
                   reason="why")
    assert exc.value.code == "invalid_transition"
    assert exc.value.exit_code == EXIT_PRECONDITION


@pytest.mark.parametrize(("before", "reason"), [("in_progress", PAUSED), ("in_review", REVIEW_NOT_CONVERGING),
                                                ("interrupted", DESIGN_CHANGED)])
def test_block_records_reason_and_previous_state(reason, before):
    result = transition(task(before), "block", reason=reason)
    assert (result["state"], result["blocked_reason"], result["blocked_from"]) == ("blocked", reason, before)


def test_block_needs_a_reason():
    with pytest.raises(FactoryError) as exc:
        transition(task("in_progress"), "block")
    assert exc.value.code == "invalid_transition"


@pytest.mark.parametrize("before", ["in_progress", "in_review", "interrupted"])
def test_unblock_returns_to_previous_state(before):
    blocked = transition(task(before), "block", reason=PAUSED)
    result = transition(blocked, "unblock")
    assert (result["state"], result["blocked_reason"], result["blocked_from"]) == (before, None, None)


def test_reapproval_releases_only_design_changed_tasks():
    blocked = transition(task("in_review"), "block", reason=DESIGN_CHANGED)
    assert transition(blocked, "reapprove")["state"] == "in_review"
    paused = transition(task("in_progress"), "block", reason=PAUSED)
    with pytest.raises(FactoryError):
        transition(paused, "reapprove")


def test_transition_does_not_mutate_its_input():
    original = task("in_progress")
    transition(original, "submit")
    assert original["state"] == "in_progress"


def test_a_stored_state_wins_over_the_computed_one():
    with pytest.raises(FactoryError):
        transition(task("done"), "claim", current="ready")
