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
    merge_requested: bool = False,
    lead_provider: str | None = None,
    lead_alive: bool = False,
    can_resume: bool = False,
    starting: bool = False,
    published_at: str | None = None,
    ci_fix_used: bool = False,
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
        merge_requested=merge_requested,
        lead_provider=lead_provider,
        lead_alive=lead_alive,
        can_resume=can_resume,
        starting=starting,
        published_at=published_at,
        ci_fix_used=ci_fix_used,
        limit_provider=limit_provider,
        limit_resets_at=limit_resets_at,
    )


def facts(
    *tasks: TaskPilotFact,
    running_count: int = 0,
    effective_max_running: int = 2,
    quota_threshold: int = 90,
    ci_fix_mode: str = "once",
    default_lead: str | None = "claude",
    default_reviewer: str | None = "codex",
    usage: dict[str, ProviderUsageFact] | None = None,
    snapshot_error: str | None = None,
    active_action: tuple[str, str] | None = None,
    landing_task: str | None = None,
) -> PilotFacts:
    return PilotFacts(
        tasks=tasks,
        running_count=running_count,
        effective_max_running=effective_max_running,
        quota_threshold=quota_threshold,
        ci_fix_mode=ci_fix_mode,
        default_lead=default_lead,
        default_reviewer=default_reviewer,
        usage=usage or {},
        snapshot_error=snapshot_error,
        active_action=active_action,
        landing_task=landing_task,
    )


def state(
    mode: str = "autopilot",
    *,
    paused: bool = False,
    tries: dict[str, Any] | None = None,
    held: dict[str, Any] | None = None,
    merge_requests: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "mode": mode,
        "paused": paused,
        "tries": tries or {},
        "held": held or {},
        "merge_requests": merge_requests or {},
    }


def test_action_table() -> None:
    assert ACTIONS == ("start", "resume", "ci_fix", "merge")


@pytest.mark.parametrize(("name", "pilot_facts", "pilot_state", "expected_action", "expected_rule"), [
    (
        "rule0_snapshot_error_never_acts",
        facts(task("CHG-1.1", state="ready", why_code="ready_to_start"), snapshot_error="git failed"),
        state(),
        "none",
        "guard_snapshot_error",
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
        "rule1_resume_over_merge_and_start",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            task("CHG-1.2", state="to_merge", why_code="not_published", in_todo=False, todo_index=None),
            task("CHG-1.3", state="blocked", why_code="usage_limit", can_resume=True, in_todo=False, todo_index=None),
            running_count=2,
            effective_max_running=2,
        ),
        state(),
        ("resume", "CHG-1.3", "resume"),
    ),
    (
        "rule5_start_respects_todo_order",
        facts(
            task("CHG-1.2", state="ready", why_code="ready_to_start", todo_index=1),
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            running_count=0,
            effective_max_running=2,
        ),
        state(),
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
        state(),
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
        state(),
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
        state(),
        ("start", "CHG-1.1", "start"),
    ),
    (
        "rule2_autopilot_merges_ready_to_merge",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            task("CHG-1.2", state="to_merge", why_code="ready_to_merge",
                 published_at="2026-12-27T11:00:00Z", in_todo=False, todo_index=None),
        ),
        state("autopilot"),
        ("merge", "CHG-1.2", "merge"),
    ),
    (
        "rule2_autopilot_merges_not_published",
        facts(task("CHG-1.2", state="to_merge", why_code="not_published",
                   in_todo=False, todo_index=None)),
        state("autopilot"),
        ("merge", "CHG-1.2", "merge"),
    ),
    (
        "rule2_autopilot_merges_incoming_review_needed",
        facts(task("CHG-1.2", state="to_merge", why_code="incoming_review_needed",
                   published_at="2026-12-27T11:00:00Z", in_todo=False, todo_index=None)),
        state("autopilot"),
        ("merge", "CHG-1.2", "merge"),
    ),
    (
        "rule2_autopilot_merges_finished",
        facts(task("CHG-1.2", state="to_merge", why_code="finished",
                   in_todo=False, todo_index=None)),
        state("autopilot"),
        ("merge", "CHG-1.2", "merge"),
    ),
    (
        "rule2_autopilot_picks_oldest_published_first",
        facts(
            task("CHG-1.1", state="to_merge", why_code="not_published",
                 published_at=None, in_todo=False, todo_index=None),
            task("CHG-1.2", state="to_merge", why_code="ready_to_merge",
                 published_at="2026-12-27T11:30:00Z", in_todo=False, todo_index=None),
            task("CHG-1.3", state="to_merge", why_code="ready_to_merge",
                 published_at="2026-12-27T10:30:00Z", in_todo=False, todo_index=None),
        ),
        state("autopilot"),
        ("merge", "CHG-1.3", "merge"),
    ),
    (
        "rule1_resume_over_rule2_merge",
        facts(
            task("CHG-1.2", state="to_merge", why_code="ready_to_merge",
                 published_at="2026-12-27T10:30:00Z", in_todo=False, todo_index=None),
            task("CHG-1.3", state="blocked", why_code="usage_limit", can_resume=True,
                 in_todo=False, todo_index=None),
        ),
        state("autopilot"),
        ("resume", "CHG-1.3", "resume"),
    ),
    (
        "rule4_pilot_ci_fix_when_slot_and_quota_ok",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            task("CHG-1.2", state="to_merge", why_code="ci_failed", lead_provider="claude",
                 lead_alive=False, ci_fix_used=False, in_todo=False, todo_index=None),
            running_count=1,
            effective_max_running=2,
        ),
        state(),
        ("ci_fix", "CHG-1.2", "ci_fix"),
    ),
    (
        "rule4_autopilot_ci_fix_after_merge",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            task("CHG-1.2", state="to_merge", why_code="ci_failed", lead_provider="claude",
                 lead_alive=False, ci_fix_used=False, in_todo=False, todo_index=None),
            running_count=0,
            effective_max_running=2,
        ),
        state("autopilot"),
        ("ci_fix", "CHG-1.2", "ci_fix"),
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
        state(),
    ),
    (
        "never_start_not_in_todo",
        facts(task("CHG-1.1", state="ready", why_code="not_queued", in_todo=False, todo_index=None)),
        state(),
    ),
    (
        "never_start_waiting_dependency",
        facts(task("CHG-1.1", state="pending", why_code="waiting_dependency", todo_index=0)),
        state(),
    ),
    (
        "never_start_already_starting",
        facts(task("CHG-1.1", state="ready", why_code="starting", starting=True, todo_index=0), running_count=1),
        state(),
    ),
    (
        "never_start_when_slots_full",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            running_count=2,
            effective_max_running=2,
        ),
        state(),
    ),
    (
        "never_start_when_quota_at_threshold",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            usage={"claude": ProviderUsageFact("claude", used_percent=90.0, resets_at="2026-12-27T14:05:00Z")},
        ),
        state(),
    ),
    (
        "never_start_when_provider_blocked_by_limit",
        facts(
            task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0),
            usage={"claude": ProviderUsageFact("claude", used_percent=50.0,
                                               resets_at="2026-12-27T14:05:00Z", blocked_by_limit=True)},
        ),
        state(),
    ),
    (
        "never_resume_before_reset",
        facts(task("CHG-1.1", state="blocked", why_code="usage_limit", can_resume=False, in_todo=False)),
        state(),
    ),
    (
        "never_resume_interrupted_task",
        facts(task("CHG-1.1", state="interrupted", why_code="agent_closed", in_todo=False)),
        state(),
    ),
    (
        "never_unblock_paused_or_blocked_task",
        facts(
            task("CHG-1.1", state="blocked", why_code="paused", in_todo=False),
            task("CHG-1.2", state="blocked", why_code="blocked", in_todo=False),
            task("CHG-1.3", state="blocked", why_code="review_stuck", in_todo=False),
            task("CHG-1.4", state="blocked", why_code="design_changed", in_todo=False),
        ),
        state(),
    ),
    (
        "never_merge_ci_running",
        facts(task("CHG-1.1", state="to_merge", why_code="ci_running", in_todo=False)),
        state("autopilot"),
    ),
    (
        "never_merge_ci_failed_when_spent",
        facts(task("CHG-1.1", state="to_merge", why_code="ci_failed", ci_fix_used=True, in_todo=False)),
        state("autopilot"),
    ),
    (
        "never_merge_scanning_blocked",
        facts(task("CHG-1.1", state="to_merge", why_code="scanning_blocked", in_todo=False)),
        state("autopilot"),
    ),
    (
        "never_merge_scanning_pending",
        facts(task("CHG-1.1", state="to_merge", why_code="scanning_pending", in_todo=False)),
        state("autopilot"),
    ),
    (
        "never_merge_incoming_findings",
        facts(task("CHG-1.1", state="to_merge", why_code="incoming_findings", in_todo=False)),
        state("autopilot"),
    ),
    (
        "never_merge_incoming_review_running",
        facts(task("CHG-1.1", state="to_merge", why_code="incoming_review_running", in_todo=False)),
        state("autopilot"),
    ),
    (
        "never_merge_pr_closed",
        facts(task("CHG-1.1", state="to_merge", why_code="pr_closed", in_todo=False)),
        state("autopilot"),
    ),
    (
        "never_merge_merge_unchecked",
        facts(task("CHG-1.1", state="to_merge", why_code="merge_unchecked", in_todo=False)),
        state("autopilot"),
    ),
    (
        "never_merge_while_landing_holder_exists",
        facts(
            task("CHG-1.1", state="to_merge", why_code="ready_to_merge", in_todo=False),
            landing_task="CHG-1.0",
        ),
        state("autopilot"),
    ),
    (
        "never_merge_while_another_task_merging",
        facts(
            task("CHG-1.0", state="to_merge", why_code="merging", in_todo=False),
            task("CHG-1.1", state="to_merge", why_code="ready_to_merge", in_todo=False),
        ),
        state("autopilot"),
    ),
    (
        "never_ci_fix_when_lead_alive",
        facts(task("CHG-1.1", state="to_merge", why_code="ci_failed", lead_alive=True, in_todo=False)),
        state(),
    ),
    (
        "never_ci_fix_when_spent",
        facts(task("CHG-1.1", state="to_merge", why_code="ci_failed", ci_fix_used=True, in_todo=False)),
        state(),
    ),
    (
        "never_ci_fix_when_disabled",
        facts(task("CHG-1.1", state="to_merge", why_code="ci_failed", in_todo=False), ci_fix_mode="off"),
        state("autopilot"),
    ),
    (
        "never_ci_fix_when_slots_full",
        facts(
            task("CHG-1.1", state="to_merge", why_code="ci_failed", in_todo=False),
            running_count=2,
            effective_max_running=2,
        ),
        state(),
    ),
    (
        "never_ci_fix_when_quota_at_threshold",
        facts(
            task("CHG-1.1", state="to_merge", why_code="ci_failed", lead_provider="codex", in_todo=False),
            usage={"codex": ProviderUsageFact("codex", used_percent=95.0, resets_at="2026-12-27T14:05:00Z")},
        ),
        state(),
    ),
    (
        "never_ci_fix_when_provider_blocked_by_limit",
        facts(
            task("CHG-1.1", state="to_merge", why_code="ci_failed", lead_provider="codex", in_todo=False),
            usage={"codex": ProviderUsageFact("codex", used_percent=40.0, blocked_by_limit=True)},
        ),
        state("autopilot"),
    ),
    (
        "never_act_on_category_approval_or_questions",
        facts(
            task("CHG-1.1", state="in_progress", why_code="category_approval", in_todo=False),
            task("CHG-1.2", state="in_progress", why_code="agent_asks", in_todo=False),
            task("CHG-1.3", state="in_progress", why_code="agent_permission", in_todo=False),
        ),
        state(),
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
        "autopilot",
        tries={"CHG-1.1 start": {"count": count, "at": AT, "error": "boom", "code": "ready_to_start"}},
    )
    assert decide(pilot_facts, pilot_state, at)["action"] == expected_action


def test_held_task_is_skipped_and_cleared_when_why_changes() -> None:
    held = {"CHG-1.1": {"action": "start", "error": "boom", "at": AT, "code": "ready_to_start"}}
    # While why_code is pilot_held, it stays held and is not cleared.
    got = decide(
        facts(task("CHG-1.1", state="ready", why_code="pilot_held", todo_index=0)),
        state(held=held),
        AT,
    )
    assert got["action"] == "none"
    assert got["stale_held"] == []
    assert got["next"]["code"] == "pilot_held"
    assert got["next"]["task"] == "CHG-1.1"

    # When person acts and why_code changes (e.g. removed from To do -> not_queued), stale_held marks it for removal.
    cleared = decide(
        facts(task("CHG-1.1", state="ready", why_code="not_queued", in_todo=False, todo_index=None)),
        state(held=held),
        AT,
    )
    assert cleared["action"] == "none"
    assert cleared["stale_held"] == ["CHG-1.1"]


@pytest.mark.parametrize(("name", "pilot_facts", "pilot_state", "expected_code", "expected_substrings"), [
    (
        "active_start",
        facts(task("CHG-1.1", state="ready", why_code="starting", starting=True, todo_index=0),
              active_action=("start", "CHG-1.1")),
        state(),
        "starting",
        ("Starting CHG-1.1",),
    ),
    (
        "paused",
        facts(task("CHG-1.1", state="ready", why_code="ready_to_start", todo_index=0)),
        state("autopilot", paused=True),
        "paused",
        ("Paused",),
    ),
    (
        "slots_full",
        facts(task("CHG-4.2", state="ready", why_code="ready_to_start", todo_index=0),
              running_count=2, effective_max_running=2),
        state(),
        "slots",
        ("CHG-4.2", "waits for a free place"),
    ),
    (
        "quota_reached",
        facts(
            task("CHG-4.2", state="ready", why_code="ready_to_start", todo_index=0),
            usage={"claude": ProviderUsageFact("claude", used_percent=92.0, resets_at="2026-12-27T14:05:00Z")},
        ),
        state(),
        "quota",
        ("CHG-4.2", "Claude at 92 %", limit_text.clock("2026-12-27T14:05:00Z") or ""),
    ),
    (
        "held",
        facts(task("CHG-4.2", state="ready", why_code="pilot_held", todo_index=0)),
        state(held={"CHG-4.2": {"action": "start", "error": "boom", "at": AT, "code": "ready_to_start"}}),
        "pilot_held",
        ("CHG-4.2", "needs you"),
    ),
    (
        "waiting_dependency",
        facts(task("CHG-4.2", state="pending", why_code="waiting_dependency",
                   why_text="Waits for CHG-4.1 to be merged.", todo_index=0)),
        state(),
        "waiting_dependency",
        ("CHG-4.2", "Waits for CHG-4.1 to be merged."),
    ),
    (
        "waiting_ci_when_todo_empty",
        facts(task("CHG-3.1", state="to_merge", why_code="ci_running",
                   why_text="PR #7: CI is still running.", in_todo=False, todo_index=None)),
        state(),
        "ci_running",
        ("CHG-3.1", "CI is still running"),
    ),
    (
        "active_ci_fix",
        facts(task("CHG-3.1", state="in_progress", why_code="working", in_todo=False, todo_index=None),
              active_action=("ci_fix", "CHG-3.1")),
        state(),
        "ci_fix",
        ("Fixing CI of CHG-3.1",),
    ),
    (
        "nothing_in_todo",
        facts(),
        state(),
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


def test_next_line_looks_past_a_waiting_first_task() -> None:
    got = decide(facts(
        task("CHG-1.1", state="pending", why_code="waiting_dependency", why_text="Waits.", todo_index=0),
        task("CHG-1.2", state="ready", why_code="ready_to_start", todo_index=1),
    ), state(), AT)
    assert got["next"]["text"] == "CHG-1.2 — ready to start"


@pytest.mark.parametrize("code", ["usage_limit", "ci_failed"])
def test_next_line_mentions_usage_limit_and_failed_ci(code: str) -> None:
    got = decide(facts(task("CHG-1.1", state="blocked", why_code=code, why_text="Stopped.", in_todo=False,
                            todo_index=None, ci_fix_used=True)), state(), AT)
    assert (got["next"]["task"], got["next"]["code"]) == ("CHG-1.1", code)


def test_backoff_from_the_future_does_not_stall() -> None:
    tries = {"CHG-1.1 start": {"count": 3, "at": "2030-01-01T00:00:00Z", "code": "ready_to_start"}}
    got = decide(facts(task("CHG-1.1", state="ready", why_code="ready_to_start")),
                 state(tries=tries), AT)
    assert got["action"] == "start"


@pytest.mark.parametrize("action,text", [("resume", "Resuming CHG-1.1"), ("merge", "Merging CHG-1.1")])
def test_next_line_names_every_running_action(action: str, text: str) -> None:
    got = decide(facts(active_action=(action, "CHG-1.1")), state(), AT)
    assert got["next"]["text"] == text


def _requested(*ids: str) -> dict[str, Any]:
    return {tid: {"at": AT, "by": "cli", "commit": "abc"} for tid in ids}


def _to_merge(task_id: str, code: str = "ready_to_merge", **kwargs: Any) -> TaskPilotFact:
    return task(task_id, state="to_merge", why_code=code, in_todo=False, todo_index=None, **kwargs)


def test_copilot_does_nothing_on_its_own() -> None:
    got = decide(facts(
        task("CHG-1.1", state="ready", why_code="ready_to_start"),
        task("CHG-1.2", state="blocked", why_code="usage_limit", can_resume=True, in_todo=False),
        _to_merge("CHG-1.3", "ci_failed"),
        _to_merge("CHG-1.4"),
    ), state("copilot"), AT)
    assert (got["action"], got["next"]["code"]) == ("none", "copilot")


@pytest.mark.parametrize("pilot_state", [
    state("copilot", merge_requests=_requested("CHG-1.2")),
    state("autopilot", paused=True, merge_requests=_requested("CHG-1.2")),
])
def test_a_requested_merge_is_served_in_copilot_and_when_paused(pilot_state: dict[str, Any]) -> None:
    got = decide(facts(
        task("CHG-1.1", state="ready", why_code="ready_to_start"),
        _to_merge("CHG-1.2", merge_requested=True),
        _to_merge("CHG-1.3", published_at="2020-01-01T00:00:00Z"),  # older, but nobody asked
    ), pilot_state, AT)
    assert (got["action"], got["task"], got["stale_requests"]) == ("merge", "CHG-1.2", [])


def test_a_requested_merge_waits_while_ci_runs() -> None:
    got = decide(facts(_to_merge("CHG-1.1", "ci_running", merge_requested=True)),
                 state("copilot", merge_requests=_requested("CHG-1.1")), AT)
    assert (got["action"], got["stale_requests"], got["next"]["task"]) == ("none", [], "CHG-1.1")


@pytest.mark.parametrize("facts_of_task", [
    _to_merge("CHG-1.1", "ci_failed", merge_requested=True),
    _to_merge("CHG-1.1", "pr_closed", merge_requested=True),
    _to_merge("CHG-1.1", "incoming_findings", merge_requested=True),
    _to_merge("CHG-1.1", merge_requested=False),  # the work changed since the person asked
    task("CHG-1.1", state="in_progress", why_code="working", merge_requested=True),
])
def test_a_merge_request_that_can_no_longer_be_served_is_dropped(facts_of_task: TaskPilotFact) -> None:
    got = decide(facts(facts_of_task), state("copilot", merge_requests=_requested("CHG-1.1")), AT)
    assert (got["action"], got["stale_requests"]) == ("none", ["CHG-1.1"])


def test_no_request_is_dropped_on_a_board_that_cannot_be_read() -> None:
    got = decide(facts(snapshot_error="git failed"), state("copilot", merge_requests=_requested("CHG-1.1")), AT)
    assert got["stale_requests"] == []


def _merge_hold(code: str = "ready_to_merge") -> dict[str, Any]:
    return {"action": "merge", "error": "boom", "at": AT, "code": code, "count": 1}


@pytest.mark.parametrize("label", ["incoming_review_needed", "ci_running", "merging", "checks_running",
                                   "merge_unchecked", "incoming_review_running"])
def test_a_merge_hold_and_its_tries_survive_the_labels_of_a_merge(label: str) -> None:
    pilot_facts = facts(task("CHG-1.1", state="to_merge", why_code=label, in_todo=False))
    for kept in ({"held": {"CHG-1.1": _merge_hold()}}, {"tries": {"CHG-1.1 merge": _merge_hold()}}):
        got = decide(pilot_facts, state("autopilot", **kept), "2026-12-27T12:00:30Z")
        assert (got["action"], got["stale_held"], got["stale_tries"]) == ("none", [], [])


@pytest.mark.parametrize("label", ["ci_failed", "incoming_findings", "working"])
def test_a_merge_hold_ends_when_the_task_really_changes(label: str) -> None:
    pilot_facts = facts(task("CHG-1.1", state="to_merge", why_code=label, in_todo=False, ci_fix_used=True))
    got = decide(pilot_facts, state("autopilot", held={"CHG-1.1": _merge_hold()},
                                    tries={"CHG-1.1 merge": _merge_hold()}), AT)
    assert (got["stale_held"], got["stale_tries"]) == (["CHG-1.1"], ["CHG-1.1 merge"])
