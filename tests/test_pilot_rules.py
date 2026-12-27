"""Table-driven unit tests for pure Pilot decision rules (`swfactory.domain.pilot`)."""

from __future__ import annotations

from typing import Any

import pytest

from swfactory.domain import limit_text
from swfactory.domain.pilot import (
    ACTIONS,
    BACKOFF_SECONDS,
    PilotFacts,
    ProviderUsageFact,
    TaskPilotFact,
    decide,
)

AT = "2026-12-27T12:00:00Z"


def task(
    task_id: str = "CHG-1.1",
    *,
    state: str = "ready",
    why_code: str = "ready_to_start",
    why_who: str = "person",
    why_text: str = "Ready to start.",
    why_next: str = "Start it.",
    in_todo: bool = True,
    todo_index: int | None = 0,
    integrate: str = "pr",
    lead_provider: str | None = None,
    can_resume: bool = False,
    starting: bool = False,
    limit_provider: str | None = None,
    limit_resets_at: str | None = None,
) -> TaskPilotFact:
    return TaskPilotFact(
        id=task_id,
        state=state,
        why_code=why_code,
        why_who=why_who,
        why_text=why_text,
        why_next=why_next,
        in_todo=in_todo,
        todo_index=todo_index,
        integrate=integrate,
        lead_provider=lead_provider,
        can_resume=can_resume,
        starting=starting,
        limit_provider=limit_provider,
        limit_resets_at=limit_resets_at,
    )


def facts(
    *tasks: TaskPilotFact,
    running_count: int = 0,
    effective_max_running: int = 2,
    quota_threshold: int = 90,
    default_lead: str | None = "claude",
    default_reviewer: str | None = "codex",
    usage: dict[str, ProviderUsageFact] | None = None,
    snapshot_error: str | None = None,
    lock_held: bool = True,
    active_action: tuple[str, str] | None = None,
    landing_task: str | None = None,
) -> PilotFacts:
    return PilotFacts(
        tasks=tasks,
        running_count=running_count,
        effective_max_running=effective_max_running,
        quota_threshold=quota_threshold,
        default_lead=default_lead,
        default_reviewer=default_reviewer,
        usage=usage or {},
        snapshot_error=snapshot_error,
        lock_held=lock_held,
        active_action=active_action,
        landing_task=landing_task,
    )


def state(
    mode: str = "pilot",
    *,
    paused: bool = False,
    tries: dict[str, Any] | None = None,
    held: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "mode": mode,
        "paused": paused,
        "tries": tries or {},
        "held": held or {},
    }


def test_action_table_has_the_five_actions() -> None:
    assert ACTIONS == ("start", "resume", "publish", "ci_fix", "merge")


@pytest.mark.parametrize(("name", "pilot_facts", "pilot_state", "expected_action", "expected_rule"), [
    (
        "rule0_copilot_never_acts",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start"),
            task("CHG-1.2", state="blocked", why_code="usage_limit", can_resume=True),
            task("CHG-1.3", state="to_merge", why_code="not_published", integrate="pr"),
        ),
        state("copilot"),
        "none",
        "guard_copilot",
    ),
    (
        "rule0_autopilot_not_enabled_in_pr1",
        facts(task("CHG-1.1", state="ready", why_code="ready_to_start")),
        state("autopilot"),
        "none",
        "guard_mode_unsupported",
    ),
    (
        "rule0_paused_never_acts",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start"),
            task("CHG-1.2", state="blocked", why_code="usage_limit", can_resume=True),
        ),
        state("pilot", paused=True),
        "none",
        "guard_paused",
    ),
    (
        "rule0_snapshot_error_never_acts",
        facts(task("CHG-1.1", state="ready", why_code="ready_to_start"), snapshot_error="git failed"),
        state("pilot"),
        "none",
        "guard_snapshot_error",
    ),
    (
        "rule0_lock_not_held_never_acts",
        facts(task("CHG-1.1", state="ready", why_code="ready_to_start"), lock_held=False),
        state("pilot"),
        "none",
        "guard_lock",
    ),
])
def test_rule0_guards(
    name: str,
    pilot_facts: PilotFacts,
    pilot_state: dict[str, Any],
    expected_action: str,
    expected_rule: str,
) -> None:
    got = decide(pilot_facts, pilot_state, AT)
    assert got["action"] == expected_action, name
    assert got["rule"] == expected_rule, name
    assert got["task"] is None, name


@pytest.mark.parametrize(("name", "pilot_facts", "pilot_state", "expected"), [
    (
        "rule1_resume_over_publish_and_start",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            task("CHG-1.2", state="to_merge", why_code="not_published", integrate="pr", in_todo=False, todo_index=None),
            task("CHG-1.3", state="blocked", why_code="usage_limit", can_resume=True, in_todo=False, todo_index=None),
            running_count=2,
            effective_max_running=2,
        ),
        state("pilot"),
        ("resume", "CHG-1.3", "resume"),
    ),
    (
        "rule3_publish_over_start",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            task("CHG-1.2", state="to_merge", why_code="not_published", integrate="pr", in_todo=False, todo_index=None),
            running_count=0,
            effective_max_running=2,
        ),
        state("pilot"),
        ("publish", "CHG-1.2", "publish"),
    ),
    (
        "rule5_start_respects_todo_order",
        facts(
            task("CHG-1.2", state="ready", why_code="ready_to_start", todo_index=1),
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            running_count=0,
            effective_max_running=2,
        ),
        state("pilot"),
        ("start", "CHG-1.1", "start"),
    ),
    (
        "rule5_skips_blocked_todo_item_and_starts_next_ready",
        facts(
            task("CHG-1.1", state="pending", why_code="waiting_dependency",
                 why_text="Waits for CHG-1.0 to be done.", todo_index=0),
            task("CHG-1.2", state="ready", why_code="ready_to_start", todo_index=1),
            running_count=0,
            effective_max_running=2,
        ),
        state("pilot"),
        ("start", "CHG-1.2", "start"),
    ),
    (
        "rule5_unknown_usage_still_starts",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            usage={},
            running_count=0,
            effective_max_running=2,
        ),
        state("pilot"),
        ("start", "CHG-1.1", "start"),
    ),
    (
        "rule5_usage_below_threshold_starts",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            usage={"claude": ProviderUsageFact("claude", used_percent=89.0, resets_at="2026-12-27T14:05:00Z")},
            running_count=0,
            effective_max_running=2,
        ),
        state("pilot"),
        ("start", "CHG-1.1", "start"),
    ),
])
def test_positive_rules_priority_and_selection(
    name: str,
    pilot_facts: PilotFacts,
    pilot_state: dict[str, Any],
    expected: tuple[str, str, str],
) -> None:
    got = decide(pilot_facts, pilot_state, AT)
    assert (got["action"], got["task"], got["rule"]) == expected, name


@pytest.mark.parametrize(("name", "pilot_facts", "pilot_state"), [
    (
        "never_start_unapproved_design",
        facts(task("CHG-1.1", state="pending", why_code="design_not_approved", todo_index=0)),
        state("pilot"),
    ),
    (
        "never_start_not_in_todo",
        facts(task("CHG-1.1", state="ready", why_code="not_queued", in_todo=False, todo_index=None)),
        state("pilot"),
    ),
    (
        "never_start_waiting_dependency",
        facts(task("CHG-1.1", state="pending", why_code="waiting_dependency", todo_index=0)),
        state("pilot"),
    ),
    (
        "never_start_already_starting",
        facts(task("CHG-1.1", state="ready", why_code="starting", starting=True, todo_index=0), running_count=1),
        state("pilot"),
    ),
    (
        "never_start_when_slots_full",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            running_count=2,
            effective_max_running=2,
        ),
        state("pilot"),
    ),
    (
        "never_start_when_quota_at_threshold",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            usage={"claude": ProviderUsageFact("claude", used_percent=90.0, resets_at="2026-12-27T14:05:00Z")},
        ),
        state("pilot"),
    ),
    (
        "never_start_when_provider_blocked_by_limit",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            usage={"claude": ProviderUsageFact("claude", used_percent=50.0,
                                               resets_at="2026-12-27T14:05:00Z", blocked_by_limit=True)},
        ),
        state("pilot"),
    ),
    (
        "never_resume_before_reset",
        facts(task("CHG-1.1", state="blocked", why_code="usage_limit", can_resume=False, in_todo=False)),
        state("pilot"),
    ),
    (
        "never_resume_interrupted_task",
        facts(task("CHG-1.1", state="interrupted", why_code="agent_closed", in_todo=False)),
        state("pilot"),
    ),
    (
        "never_unblock_paused_or_blocked_task",
        facts(
            task("CHG-1.1", state="blocked", why_code="paused", in_todo=False),
            task("CHG-1.2", state="blocked", why_code="blocked", in_todo=False),
            task("CHG-1.3", state="blocked", why_code="review_stuck", in_todo=False),
            task("CHG-1.4", state="blocked", why_code="design_changed", in_todo=False),
        ),
        state("pilot"),
    ),
    (
        "never_publish_merge_mode_task",
        facts(task("CHG-1.1", state="to_merge", why_code="not_published", integrate="merge", in_todo=False)),
        state("pilot"),
    ),
    (
        "never_merge_ready_to_merge_in_pilot",
        facts(task("CHG-1.1", state="to_merge", why_code="ready_to_merge", integrate="pr", in_todo=False)),
        state("pilot"),
    ),
    (
        "never_act_on_ci_failed_in_pr1",
        facts(task("CHG-1.1", state="to_merge", why_code="ci_failed", integrate="pr", in_todo=False)),
        state("pilot"),
    ),
    (
        "never_act_on_category_approval_or_questions",
        facts(
            task("CHG-1.1", state="in_progress", why_code="category_approval", in_todo=False),
            task("CHG-1.2", state="in_progress", why_code="agent_asks", in_todo=False),
            task("CHG-1.3", state="in_progress", why_code="agent_permission", in_todo=False),
        ),
        state("pilot"),
    ),
])
def test_never_cases_produce_no_action(name: str, pilot_facts: PilotFacts, pilot_state: dict[str, Any]) -> None:
    got = decide(pilot_facts, pilot_state, AT)
    assert got["action"] == "none", name


@pytest.mark.parametrize(("count", "at", "expected_action"), [
    # Failure 1 at 12:00:00 -> backoff 60s -> blocked at 12:00:59, retries at 12:01:00
    (1, "2026-12-27T12:00:59Z", "none"),
    (1, "2026-12-27T12:01:00Z", "start"),
    # Failure 2 at 12:00:00 -> backoff 300s -> blocked at 12:04:59, retries at 12:05:00
    (2, "2026-12-27T12:04:59Z", "none"),
    (2, "2026-12-27T12:05:00Z", "start"),
    # Failure 3 at 12:00:00 -> backoff 900s -> blocked at 12:14:59, retries at 12:15:00
    (3, "2026-12-27T12:14:59Z", "none"),
    (3, "2026-12-27T12:15:00Z", "start"),
])
def test_backoff_schedule_1_5_15_minutes(count: int, at: str, expected_action: str) -> None:
    assert BACKOFF_SECONDS == (60, 300, 900)
    pilot_facts = facts(task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0))
    pilot_state = state(
        "pilot",
        tries={"CHG-1.1 start": {"count": count, "at": AT, "error": "boom", "code": "ready_to_start"}},
    )
    assert decide(pilot_facts, pilot_state, at)["action"] == expected_action


def test_held_task_is_skipped_and_cleared_when_why_changes() -> None:
    held = {"CHG-1.1": {"action": "start", "error": "boom", "at": AT, "code": "ready_to_start"}}
    # While why_code is pilot_held, it stays held and is not cleared.
    got = decide(
        facts(task("CHG-1.1", state="ready", why_code="pilot_held", todo_index=0)),
        state("pilot", held=held),
        AT,
    )
    assert got["action"] == "none"
    assert got["stale_held"] == []
    assert got["next"]["code"] == "pilot_held"
    assert got["next"]["task"] == "CHG-1.1"

    # When person acts and why_code changes (e.g. removed from To do -> not_queued), stale_held marks it for removal.
    cleared = decide(
        facts(task("CHG-1.1", state="ready", why_code="not_queued", in_todo=False, todo_index=None)),
        state("pilot", held=held),
        AT,
    )
    assert cleared["action"] == "none"
    assert cleared["stale_held"] == ["CHG-1.1"]


@pytest.mark.parametrize(("name", "pilot_facts", "pilot_state", "expected_code", "expected_substrings"), [
    (
        "active_start",
        facts(task("CHG-1.1", state="ready", why_code="starting", starting=True, todo_index=0),
              active_action=("start", "CHG-1.1")),
        state("pilot"),
        "starting",
        ("Starting CHG-1.1",),
    ),
    (
        "paused",
        facts(task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0)),
        state("pilot", paused=True),
        "paused",
        ("Paused",),
    ),
    (
        "slots_full",
        facts(task("CHG-4.2", state="ready", why_code="ready_to_start", todo_index=0),
              running_count=2, effective_max_running=2),
        state("pilot"),
        "slots",
        ("CHG-4.2", "waits for a free place"),
    ),
    (
        "quota_reached",
        facts(
            task("CHG-4.2", state="ready", why_code="ready_to_start", todo_index=0),
            usage={"claude": ProviderUsageFact("claude", used_percent=92.0, resets_at="2026-12-27T14:05:00Z")},
        ),
        state("pilot"),
        "quota",
        ("CHG-4.2", "Claude at 92 %", limit_text.clock("2026-12-27T14:05:00Z") or ""),
    ),
    (
        "held",
        facts(task("CHG-4.2", state="ready", why_code="pilot_held", todo_index=0)),
        state("pilot", held={"CHG-4.2": {"action": "start", "error": "boom", "at": AT, "code": "ready_to_start"}}),
        "pilot_held",
        ("CHG-4.2", "needs you"),
    ),
    (
        "waiting_dependency",
        facts(task("CHG-4.2", state="pending", why_code="waiting_dependency",
                   why_text="Waits for CHG-4.1 to be merged.", todo_index=0)),
        state("pilot"),
        "waiting_dependency",
        ("CHG-4.2", "Waits for CHG-4.1 to be merged."),
    ),
    (
        "waiting_ci_when_todo_empty",
        facts(task("CHG-3.1", state="to_merge", why_code="ci_running",
                   why_text="PR #7: CI is still running.", in_todo=False, todo_index=None)),
        state("pilot"),
        "ci_running",
        ("CHG-3.1", "CI is still running"),
    ),
    (
        "nothing_in_todo",
        facts(),
        state("pilot"),
        "empty",
        ("Nothing in To do",),
    ),
])
def test_next_line(
    name: str,
    pilot_facts: PilotFacts,
    pilot_state: dict[str, Any],
    expected_code: str,
    expected_substrings: tuple[str, ...],
) -> None:
    got = decide(pilot_facts, pilot_state, AT)
    assert got["next"]["code"] == expected_code, name
    for part in expected_substrings:
        assert part in got["next"]["text"], (name, got["next"]["text"])
