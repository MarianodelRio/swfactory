"""Tests for deterministic 'why' explanations (domain, app, and CLI)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from swfactory.core.output import MASK
from swfactory.domain import why as domain_why
from swfactory.domain.why import CODES, RunFact, TaskFacts, explain_task
from swfactory.domain.why_planning import (
    CHANGE_CODES,
    IDEA_CODES,
    ChangeFacts,
    IdeaFacts,
    explain_change,
    explain_idea,
)

AT = "2026-12-27T12:00:00Z"


def base_facts(**overrides: Any) -> TaskFacts:
    defaults: dict[str, Any] = {
        "id": "CHG-1.1",
        "change": "CHG-1",
        "state": "in_progress",
        "approved": True,
        "liveness": "alive",
        "lead_run": RunFact(id="CHG-1.1-lead-1", role="lead", state="working", created_at="2026-12-27T11:55:00Z"),
        "attempt_started_at": "2026-12-27T11:55:00Z",
    }
    defaults.update(overrides)
    return TaskFacts(**defaults)


def _run(state: str = "working", role: str = "lead", **kw: Any) -> RunFact:
    return RunFact(id=f"CHG-1.1-{role}-1", role=role, state=state, **kw)


TASK_CASES: list[tuple[str, dict[str, Any], str, str, str]] = [
    ("start_failed", {"start_failed_reason": "no space", "start_failed_at": AT},
     "start_failed", "person", "Did not start: no space"),
    ("pilot_held", {"pilot_held_action": "start", "pilot_held_error": "no space", "pilot_held_at": AT},
     "pilot_held", "person", "The pilot could not start it: no space"),
    ("starting", {"starting_since": AT},
     "starting", "factory", "Starting: workspace and lead agent."),
    ("merged_cleanup", {"state": "done", "cleanup_pending": True, "merged_at": AT},
     "merged_cleanup", "person", "Merged. Its workspace is still there."),
    ("done", {"state": "done", "merged_at": AT},
     "done", "nobody", "Merged."),
    ("design_not_approved", {"state": "pending", "approved": False},
     "design_not_approved", "person", "The design of CHG-1 is not approved."),
    ("waiting_dependency", {
        "state": "pending",
        "depends_on": ("CHG-1.0",),
        "dep_states": {"CHG-1.0": "in_progress"},
        "dep_facts": {"CHG-1.0": base_facts(id="CHG-1.0", lead_run=_run("asking", question="Which DB?"))},
    }, "waiting_dependency", "person", "Waits for CHG-1.0 to be done."),
    ("not_queued", {"state": "ready", "in_todo": False},
     "not_queued", "person", "Ready; not in To do."),
    ("ready_to_start", {"state": "ready", "in_todo": True},
     "ready_to_start", "person", "Ready to start."),
    ("workspace_missing", {"broken_link": True},
     "workspace_missing", "person", "Its workspace folder is gone."),
    ("usage_limit_waiting", {
        "state": "blocked", "blocked_reason": "usage_limit",
        "limit_name": "Claude", "limit_until": "15:00", "limit_resets_at": "2026-12-27T15:00:00Z",
        "limit_can_resume": False, "limit_seen_at": AT,
    }, "usage_limit", "nobody", "Claude usage limit until 15:00."),
    ("design_changed", {"state": "blocked", "blocked_reason": "design_changed", "approved": False},
     "design_changed", "person", "The design changed."),
    ("design_change_requested", {"state": "blocked", "blocked_reason": "design_change_requested",
                                 "designer_busy": True},
     "design_change_requested", "agent", "Waiting for the design change."),
    ("paused", {"state": "blocked", "blocked_reason": "paused"},
     "paused", "person", "Paused by you."),
    ("review_stuck", {"state": "blocked", "blocked_reason": "review_not_converging"},
     "review_stuck", "person", "The review keeps finding problems after several rounds."),
    ("blocked", {"state": "blocked", "blocked_reason": "need API key", "blocked_suggestion": "continue"},
     "blocked", "person", "Stopped: need API key"),
    ("setup_failed", {"lead_run": _run("setup_failed", liveness="finished", end_reason="setup_failed", ended_at=AT)},
     "setup_failed", "person", "Preparing the workspace failed; the agent did not start."),
    ("account_error", {"lead_run": _run("error", provider_name="Claude", error_kind="account", last_event_at=AT)},
     "account_error", "person", "Claude cannot use your account."),
    ("agent_asks", {"lead_run": _run("asking", question="Proceed?", last_event_at=AT)},
     "agent_asks", "person", "The agent asks: Proceed?"),
    ("agent_permission", {"lead_run": _run("waiting", last_event_at=AT)},
     "agent_permission", "person", "The agent waits for your permission."),
    ("agent_unstarted", {"lead_run": _run("unstarted", created_at=AT)},
     "agent_unstarted", "person", "The agent waits for you to start it."),
    ("agent_error", {"lead_run": _run("error", detail="crash", last_event_at=AT)},
     "agent_error", "person", "The agent failed: crash"),
    ("pr_closed", {"state": "to_merge", "pr_number": 42, "pr_closed": True},
     "pr_closed", "person", "PR #42 was closed without merging."),
    ("agent_closed", {"state": "interrupted", "liveness": "finished",
                      "lead_run": _run("ended", liveness="finished", has_session=True, ended_at=AT)},
     "agent_closed", "person", "Its agent stopped before finishing."),
    ("agent_closed", {"state": "in_review", "liveness": "finished", "review_status": "passed"},
     "agent_closed", "person", "The review passed and no agent is working on it."),
    ("agent_closed", {"state": "in_review", "liveness": "finished", "review_status": "failed"},
     "agent_closed", "person", "The review found problems and no agent is working on them."),
    ("category_approval", {"sensitive_waiting": "migrations"},
     "category_approval", "person", "Waits for your approval of 'migrations'."),
    ("approval_expired", {"sensitive_expired": "migrations"},
     "approval_expired", "person", "Your approval of 'migrations' expired."),
    ("checks_queued", {"verify_state": "queued", "verify_position": 2, "verify_since": AT},
     "checks_queued", "factory", "Checks wait their turn: 2 in line."),
    ("checks_running", {"verify_state": "running", "verify_step": "pytest", "verify_since": AT},
     "checks_running", "factory", "Running checks: pytest."),
    ("pause_requested", {"pause_requested_at": AT},
     "pause_requested", "agent", "You asked to pause."),
    ("review_running", {"state": "in_review", "review_status": "running", "review_round": 2},
     "review_running", "agent", "Review running (round 2)."),
    ("reviewer_ended", {"state": "in_review", "review_status": "reviewer_ended", "lead_run": _run("idle")},
     "reviewer_ended", "person", "The reviewer ended without a result."),
    ("fixing_findings", {"state": "in_review", "review_status": "failed"},
     "fixing_findings", "agent", "Fixing review findings."),
    ("findings_unattended", {"state": "in_review", "review_status": "failed", "lead_run": _run("idle")},
     "findings_unattended", "person", "The review found problems and no agent is working on them."),
    ("agent_idle", {"lead_run": _run("idle", last_event_at=AT)},
     "agent_idle", "person", "The agent is stopped, waiting for you."),
    ("checks_failed", {"checks_failed": ("unit",), "checks_failed_at": AT},
     "checks_failed", "agent", "Local checks failed: unit."),
    ("changes_requested", {"rework_round": 1, "rework_at": AT},
     "changes_requested", "agent", "Working on your changes (round 1)."),
    ("agent_starting", {"lead_run": _run("starting", created_at=AT)},
     "agent_starting", "factory", "The agent is starting."),
    ("working_quiet", {"checkpoint_at": "2026-12-27T11:40:00Z"},
     "working_quiet", "agent", "Working; no news for 20 min."),
    ("working", {"checkpoint_at": "2026-12-27T11:58:00Z", "checkpoint_next": "Run tests"},
     "working", "agent", "The agent is working."),
    ("agent_unknown", {"liveness": "unknown", "lead_run": None},
     "agent_unknown", "person", "Cannot tell if its agent runs."),
    ("incoming_review_running", {"state": "to_merge", "review_status": "running"},
     "incoming_review_running", "agent", "Reviewing the code that came in."),
    ("incoming_findings", {"state": "to_merge", "review_status": "failed"},
     "incoming_findings", "person", "The review of what came in found problems."),
    ("incoming_review_needed", {"state": "to_merge", "review_status": "stale"},
     "incoming_review_needed", "person", "New code came in that nobody reviewed."),
    ("merging", {"state": "to_merge", "landing_since": AT},
     "merging", "factory", "Being merged now."),
    ("ci_failed", {"state": "to_merge", "pr_number": 7, "ci_checked": True, "ci_state": "failed"},
     "ci_failed", "person", "PR #7: CI failed."),
    ("ci_running", {"state": "to_merge", "pr_number": 7, "ci_checked": True, "ci_state": "pending"},
     "ci_running", "ci", "PR #7: CI is still running."),
    ("ci_unreadable", {"state": "to_merge", "pr_number": 7, "ci_checked": True, "ci_error": "gh: not logged in"},
     "ci_unreadable", "person", "PR #7: CI could not be read: gh: not logged in"),
    ("scanning_blocked", {"state": "to_merge", "pr_number": 7, "ci_checked": True, "scanning_blocked_count": 2},
     "scanning_blocked", "person", "2 new code scanning alerts on PR #7."),
    ("scanning_pending", {"state": "to_merge", "pr_number": 7, "ci_checked": True, "scanning_pending": True},
     "scanning_pending", "ci", "Code scanning has not finished."),
    ("merge_failed", {"state": "to_merge", "pr_number": 7, "ci_checked": True, "merge_failed": {
        "text": "GitHub refused the merge.", "msg": {"key": "GitHub refused the merge."}, "at": AT}},
     "merge_failed", "person", "GitHub refused the merge."),
    ("not_published", {"state": "to_merge", "unpublished": True},
     "not_published", "person", "Finished, not published."),
    ("pushed_no_pr", {"state": "to_merge", "published_at": AT, "base_branch": "main"},
     "pushed_no_pr", "person", "Branch pushed, no pull request."),
    ("merge_unchecked", {"state": "to_merge", "merge_wait_error": "gh timeout", "merge_wait_checked_at": AT},
     "merge_unchecked", "person", "Cannot check GitHub for the merge: gh timeout"),
    ("ready_to_merge", {"state": "to_merge", "pr_number": 7, "ci_checked": True},
     "ready_to_merge", "person", "Ready to merge: PR #7."),
    ("finished", {"state": "to_merge"},
     "finished", "person", "Finished."),
]


@pytest.mark.parametrize(("name", "overrides", "code", "who", "text"), TASK_CASES)
def test_task_codes(name: str, overrides: dict[str, Any], code: str, who: str, text: str) -> None:
    got = explain_task(base_facts(**overrides), AT)
    assert got["code"] == code, name
    assert got["who"] == who, name
    assert got["text"] == text, name


def test_every_task_code_covered() -> None:
    covered = {row[2] for row in TASK_CASES}
    assert covered == CODES - {"unknown"}


@pytest.mark.parametrize(("name", "overrides", "expected_code"), [
    ("asks_over_checks_running", {"lead_run": _run("asking", question="?"), "verify_state": "running"}, "agent_asks"),
    ("usage_limit_over_review_failed", {
        "state": "blocked", "blocked_reason": "usage_limit", "review_status": "failed"}, "usage_limit"),
    ("ci_failed_over_unpublished", {
        "state": "to_merge", "pr_number": 9, "ci_checked": True, "ci_state": "failed", "unpublished": True},
     "ci_failed"),
    ("design_changed_over_asks", {
        "approved": False, "lead_run": _run("asking", question="?")}, "design_changed"),
    ("pr_closed_over_ci_failed", {
        "state": "to_merge", "pr_number": 9, "pr_closed": True, "ci_checked": True, "ci_state": "failed"},
     "pr_closed"),
])
def test_precedence_pairs(name: str, overrides: dict[str, Any], expected_code: str) -> None:
    assert explain_task(base_facts(**overrides), AT)["code"] == expected_code


def test_dependency_chain_and_cycle() -> None:
    c = base_facts(id="CHG-1.3", state="in_progress", lead_run=_run("asking", question="Name?"),
                   attempt_started_at="2026-12-27T11:00:00Z")
    b = base_facts(id="CHG-1.2", state="pending", depends_on=("CHG-1.3",),
                   dep_states={"CHG-1.3": "in_progress"}, dep_facts={"CHG-1.3": c})
    a = base_facts(id="CHG-1.1", state="pending", depends_on=("CHG-1.2",),
                   dep_states={"CHG-1.2": "pending"}, dep_facts={"CHG-1.2": b})
    got = explain_task(a, AT)
    assert got["code"] == "waiting_dependency"
    assert got["who"] == "person"
    assert "CHG-1.2" in got["text"]

    # Cycle: X -> Y -> X
    x = base_facts(id="CHG-1.1", state="pending", depends_on=("CHG-1.2",), dep_states={"CHG-1.2": "pending"})
    y = base_facts(id="CHG-1.2", state="pending", depends_on=("CHG-1.1",),
                   dep_states={"CHG-1.1": "pending"}, dep_facts={"CHG-1.1": x})
    x_with_cycle = base_facts(id="CHG-1.1", state="pending", depends_on=("CHG-1.2",),
                              dep_states={"CHG-1.2": "pending"}, dep_facts={"CHG-1.2": y})
    cycle_why = explain_task(x_with_cycle, AT)
    assert cycle_why["code"] == "waiting_dependency"
    assert "cycle" in cycle_why["next"].lower()


@pytest.mark.parametrize("state", ["pending", "ready", "in_progress", "in_review",
                                   "blocked", "interrupted", "to_merge", "done"])
@pytest.mark.parametrize("review_status", [None, "running", "failed", "stale", "passed", "reviewer_ended"])
@pytest.mark.parametrize("run_state", ["starting", "working", "waiting", "asking", "idle",
                                       "limited", "error", "setup_failed", "unstarted", "ended"])
def test_totality_never_unknown(state: str, review_status: str | None, run_state: str) -> None:
    liveness = "finished" if run_state == "ended" else "alive"
    facts = base_facts(
        state=state,
        blocked_reason="paused" if state == "blocked" else None,
        review_status=review_status,
        lead_run=_run(run_state, liveness=liveness),
    )
    assert explain_task(facts, AT)["code"] != "unknown"


def test_determinism_and_masking() -> None:
    secret_q = "Use token ghp_123456789012345678901234567890?\n" + "x" * 200
    f = base_facts(lead_run=_run("asking", question=secret_q))
    w1 = explain_task(f, AT)
    w2 = explain_task(f, AT)
    assert w1 == w2
    assert "ghp_" not in w1["text"]
    assert MASK in w1["text"]
    assert "\n" not in w1["text"]
    assert len(w1["msg"]["params"]["question"]) <= domain_why.PARAM_MAX_CHARS


def test_ready_to_merge_partial_without_ci() -> None:
    got = explain_task(base_facts(state="to_merge", pr_number=5, ci_checked=False), AT)
    assert got["code"] == "ready_to_merge"
    assert got["partial"] is True
    assert got["next"] == "Review and merge it, or request changes."


CHANGE_CASES: list[tuple[ChangeFacts, str, str]] = [
    (ChangeFacts(id="CHG-1", phase="rejected", rejected_reason="out of scope"), "change_rejected", "nobody"),
    (ChangeFacts(id="CHG-1", phase="done"), "change_done", "nobody"),
    (ChangeFacts(id="CHG-1", phase="in_design", designer=_run("asking", role="designer", question="?")),
     "designer_asks", "person"),
    (ChangeFacts(id="CHG-1", phase="in_design", designer=_run("waiting", role="designer")),
     "designer_permission", "person"),
    (ChangeFacts(id="CHG-1", phase="in_design", designer=_run("unstarted", role="designer")),
     "designer_unstarted", "person"),
    (ChangeFacts(id="CHG-1", phase="in_design", designer=_run("error", role="designer", detail="boom")),
     "designer_error", "person"),
    (ChangeFacts(id="CHG-1", phase="in_design", designer=_run("limited", role="designer"),
                 designer_limit_name="Claude", designer_limit_resets_at="2026-12-27T15:00:00Z"),
     "designer_limit", "nobody"),
    (ChangeFacts(id="CHG-1", phase="awaiting_approval", reapproval=True), "design_changed", "person"),
    (ChangeFacts(id="CHG-1", phase="awaiting_approval", critique_running=True), "critique_running", "agent"),
    (ChangeFacts(id="CHG-1", phase="awaiting_approval", critique_running=True, reapproval=True),
     "critique_running", "agent"),
    (ChangeFacts(id="CHG-1", phase="awaiting_approval", blockers_count=2), "awaiting_approval", "person"),
    (ChangeFacts(id="CHG-1", phase="in_design", designer=_run("idle", role="designer")), "designer_idle", "person"),
    (ChangeFacts(id="CHG-1", phase="in_design", designer=_run("working", role="designer")), "designing", "agent"),
    (ChangeFacts(id="CHG-1", phase="in_design"), "designer_closed", "person"),
    (ChangeFacts(id="CHG-1", phase="in_development",
                 tasks=(("CHG-1.1", explain_task(base_facts(lead_run=_run("asking", question="?")), AT)),)),
     "tasks_need_you", "person"),
    (ChangeFacts(id="CHG-1", phase="in_development",
                 tasks=(("CHG-1.1", explain_task(base_facts(), AT)),)),
     "tasks_moving", "agent"),
    (ChangeFacts(id="CHG-1", phase="approved",
                 tasks=(("CHG-1.1", explain_task(base_facts(state="ready", in_todo=False), AT)),)),
     "tasks_waiting", "person"),
]


@pytest.mark.parametrize(("facts", "code", "who"), CHANGE_CASES)
def test_change_codes(facts: ChangeFacts, code: str, who: str) -> None:
    got = explain_change(facts, AT)
    assert got["code"] == code
    assert got["who"] == who


def test_every_change_code_covered() -> None:
    assert {c[1] for c in CHANGE_CASES} == CHANGE_CODES - {"unknown"}


IDEA_CASES: list[tuple[IdeaFacts, str, str]] = [
    (IdeaFacts(id="idea-1", state="open"), "idea_new", "person"),
    (IdeaFacts(id="idea-1", state="designing", designer=_run("asking", role="designer", question="?")),
     "designer_asks", "person"),
    (IdeaFacts(id="idea-1", state="designing", designer=_run("waiting", role="designer")),
     "designer_permission", "person"),
    (IdeaFacts(id="idea-1", state="designing", designer=_run("unstarted", role="designer")),
     "designer_unstarted", "person"),
    (IdeaFacts(id="idea-1", state="designing", designer=_run("error", role="designer", detail="err")),
     "designer_error", "person"),
    (IdeaFacts(id="idea-1", state="designing", designer=_run("limited", role="designer"),
                 designer_limit_name="Claude"),
     "designer_limit", "person"),
    (IdeaFacts(id="idea-1", state="designing", designer=_run("idle", role="designer")),
     "designer_idle", "person"),
    (IdeaFacts(id="idea-1", state="designing", designer=_run("working", role="designer")),
     "designing", "agent"),
    (IdeaFacts(id="idea-1", state="designing"), "designer_closed", "person"),
]


@pytest.mark.parametrize(("facts", "code", "who"), IDEA_CASES)
def test_idea_codes(facts: IdeaFacts, code: str, who: str) -> None:
    got = explain_idea(facts, AT)
    assert got["code"] == code
    assert got["who"] == who


def test_every_idea_code_covered() -> None:
    assert {c[1] for c in IDEA_CASES} == IDEA_CODES - {"unknown"}


# --- Integration tests: entered_at, landing_holder, app/why, next_step, CLI parity ---


def test_entered_at_scans_tail(tmp_path: Path) -> None:
    from swfactory.domain import task_states
    from swfactory.store.state import TaskStore, empty_state

    store = TaskStore(tmp_path)
    assert store.entered_at("CHG-1.1") is None

    store.update_task("CHG-1.1", lambda _: {**empty_state("CHG-1.1"), "state": "in_progress"}, "claim")
    t_blocked_1 = store.update_task(
        "CHG-1.1", lambda s: task_states.transition(s, "block", reason="paused"), "block"
    )
    assert t_blocked_1["state"] == "blocked"
    first_at = store.entered_at("CHG-1.1")
    assert first_at is not None

    # Another event while still blocked+paused keeps the original entered_at
    store.update_task("CHG-1.1", lambda s: {**s, "notes": [{"at": first_at, "text": "hi", "read": False}]}, "note")
    assert store.entered_at("CHG-1.1") == first_at


def test_landing_holder_does_not_take_lock(tmp_path: Path) -> None:
    import json
    import os

    from swfactory.store import locks

    assert locks.landing_holder(tmp_path) is None
    holder = tmp_path / "locks" / "landing.holder"
    holder.parent.mkdir(parents=True)
    holder.write_text(json.dumps({"task": "CHG-1.1", "pid": os.getpid(), "started_at": AT}), encoding="utf-8")
    got = locks.landing_holder(tmp_path)
    assert got is not None and got["task"] == "CHG-1.1"
    # Verify landing_turn can still acquire the lock because landing_holder did not lock it
    with locks.landing_turn(tmp_path, "CHG-1.2") as (acquired, _):
        assert acquired is True


def test_app_why_and_cli_parity(project, store, capsys) -> None:  # noqa: F811
    import json

    from conftest import TASK

    from swfactory.cli import dispatch as swfactory_cli
    from swfactory.domain import task_states
    from swfactory.store import runs
    from swfactory.store.state import empty_state

    # Interrupted task with a finished lead run (with session_id)
    run = runs.create(store.root, {"kind": "task", "id": TASK}, "lead", "claude", "p", str(project.root), "t")
    runs.update(store.root, run["id"], lambda r: {
        **r, "status": "finished", "end_reason": "stopped", "ended_at": AT, "session_id": "s1",
    })
    store.update_task(TASK, lambda _: {
        **empty_state(TASK),
        "state": "in_progress",
        "workspace": {"branch": "feat/1", "path": str(project.root)},
        "attempts": [{"id": 1, "agent": "claude", "run": run["id"], "started_at": AT}],
    }, "claim")

    assert swfactory_cli.main(["task", "show", TASK, "--json"]) == 0
    show_compact = json.loads(capsys.readouterr().out)["data"]
    assert show_compact["why"]["code"] == "agent_closed"
    assert "msg" not in show_compact["why"]

    assert swfactory_cli.main(["task", "show", TASK, "--full", "--json"]) == 0
    show_full = json.loads(capsys.readouterr().out)["data"]
    assert show_full["why"]["code"] == "agent_closed"
    assert "msg" in show_full["why"]

    assert swfactory_cli.main(["status", "--json"]) == 0
    status_compact = json.loads(capsys.readouterr().out)["data"]
    row = next(t for t in status_compact["tasks"] if t["id"] == TASK)
    assert row["why"]["code"] == show_full["why"]["code"]
    assert row["why"]["who"] == show_full["why"]["who"]
    assert any(c["id"] == "CHG-0012" and c["why"]["code"] == "tasks_need_you" for c in status_compact["changes"])

    # Blocked by design_changed (with unapproved design): next_step points to design approve, not task unblock
    design_file = project.root / ".factory" / "changes" / "CHG-0012" / "design.md"
    design_file.write_text(design_file.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    store.update_task(TASK, lambda s: task_states.transition(s, "block", reason=task_states.DESIGN_CHANGED), "block")
    assert swfactory_cli.main(["status", "--full", "--json"]) == 0
    blocked_row = next(t for t in json.loads(capsys.readouterr().out)["data"]["tasks"] if t["id"] == TASK)
    assert blocked_row["why"]["code"] == "design_changed"
    assert "design approve" in blocked_row["next_step"]
    assert "task unblock" not in blocked_row["next_step"]


def test_app_why_to_merge_without_ci_is_partial(project, store, capsys) -> None:  # noqa: F811
    import json

    from conftest import TASK

    from swfactory.cli import dispatch as swfactory_cli
    from swfactory.store.state import empty_state

    store.update_task(TASK, lambda _: {
        **empty_state(TASK),
        "state": "to_merge",
        "workspace": {"branch": "feat/1", "path": str(project.root)},
        "published_at": AT,
        "pull_request": {"number": 5, "url": "https://example.test/pr/5"},
    }, "finish")

    assert swfactory_cli.main(["task", "show", TASK, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["why"]["code"] == "ready_to_merge"
    assert data["why"]["partial"] is True
    assert data["why"]["next"] == "Review and merge it, or request changes."


def test_explain_task_explicit_landing_none_does_not_read_lock(project, store, monkeypatch) -> None:  # noqa: F811
    from conftest import TASK

    from swfactory.app import snapshot, task_context
    from swfactory.app import why as app_why
    from swfactory.app.task import catalog as task_catalog
    from swfactory.store import locks

    ctx = task_context.Context(project.root, store)
    all_tasks = task_catalog.catalog(ctx, sync=False)
    task = all_tasks[TASK]
    calls = 0
    real_landing = locks.landing_holder

    def counted_landing(root):
        nonlocal calls
        calls += 1
        return real_landing(root)

    monkeypatch.setattr(locks, "landing_holder", counted_landing)
    repo = replace(snapshot.read(ctx, catalog=all_tasks), landing=None)
    calls = 0
    app_why.explain_task(task, None, ctx, repo=repo)
    assert calls == 0
    app_why.explain_task(task, None, ctx)
    assert calls == 1



@pytest.mark.parametrize("review_status", ["stale", "missing"])
@pytest.mark.parametrize(("ci_state", "code"), [("failed", "ci_failed"), ("pending", "ci_running")])
def test_failed_or_running_ci_wins_over_an_unreviewed_update(review_status: str, ci_state: str, code: str) -> None:
    facts = base_facts(state="to_merge", pr_number=7, ci_checked=True, ci_state=ci_state,
                       review_status=review_status, lead_run=None, liveness=None)
    assert explain_task(facts, AT)["code"] == code


@pytest.mark.parametrize("phase", ("approved", "in_development"))
def test_idle_designer_after_approval_does_not_claim_designer_needs_you(phase: str) -> None:
    task_why = explain_task(base_facts(state="ready", in_todo=False), AT)
    got = explain_change(
        ChangeFacts(
            id="CHG-1",
            phase=phase,
            designer=_run("idle", role="designer"),
            tasks=(("CHG-1.1", task_why),),
        ),
        AT,
    )
    assert got["code"] != "designer_idle"
    assert got["code"] == "tasks_waiting"


@pytest.mark.parametrize("state", ("working", "starting"))
def test_busy_designer_in_awaiting_approval_is_not_ready_for_person(state: str) -> None:
    got = explain_change(
        ChangeFacts(id="CHG-1", phase="awaiting_approval", designer=_run(state, role="designer")),
        AT,
    )
    assert got["code"] == "designing"
    assert got["who"] == "agent"

    reapproval = explain_change(
        ChangeFacts(id="CHG-1", phase="awaiting_approval", reapproval=True, designer=_run(state, role="designer")),
        AT,
    )
    assert reapproval["code"] == "designing"
    assert reapproval["who"] == "agent"


def test_idle_designer_with_open_subagent_is_busy() -> None:
    idle_with_sub = _run("idle", role="designer", subagent_running=True)
    assert explain_change(ChangeFacts(id="CHG-1", phase="in_design", designer=idle_with_sub), AT)["code"] == "designing"
    assert explain_change(
        ChangeFacts(id="CHG-1", phase="awaiting_approval", designer=idle_with_sub), AT
    )["code"] == "designing"
    assert explain_idea(IdeaFacts(id="I-1", state="designing", designer=idle_with_sub), AT)["code"] == "designing"


@pytest.mark.parametrize("state", ("asking", "error", "limited", "unstarted"))
@pytest.mark.parametrize("phase", ("approved", "in_development"))
def test_post_approval_designer_non_waiting_states_do_not_hide_tasks(phase: str, state: str) -> None:
    task_why = explain_task(base_facts(state="ready", in_todo=False), AT)
    got = explain_change(
        ChangeFacts(
            id="CHG-1",
            phase=phase,
            designer=_run(state, role="designer", question="Start CHG-1.1?", detail="boom"),
            tasks=(("CHG-1.1", task_why),),
        ),
        AT,
    )
    assert got["code"] == "tasks_waiting"


@pytest.mark.parametrize("phase", ("approved", "in_development"))
def test_post_approval_designer_waiting_permission_still_shows(phase: str) -> None:
    task_why = explain_task(base_facts(state="ready", in_todo=False), AT)
    got = explain_change(
        ChangeFacts(
            id="CHG-1",
            phase=phase,
            designer=_run("waiting", role="designer"),
            tasks=(("CHG-1.1", task_why),),
        ),
        AT,
    )
    assert got["code"] == "designer_permission"
    assert got["who"] == "person"


def test_app_why_detects_open_subagent_without_status_key(project, store) -> None:  # noqa: F811
    from conftest import TASK
    from launcher_support import set_liveness

    from swfactory.app import snapshot, task_context
    from swfactory.app import why as app_why
    from swfactory.app.design import planning
    from swfactory.app.task import catalog as task_catalog
    from swfactory.store import runs
    from swfactory.store.state import empty_state

    ctx = task_context.Context(project.root, store)
    lead = runs.create(store.root, {"kind": "task", "id": TASK}, "lead", "claude", "p", str(project.root), "t")
    set_liveness(store.root, lead["id"], "alive")
    runs.record_event(store.root, lead["id"], "SubagentStart", {"agent_id": "sub-1", "agent_type": "Explore"})
    runs.record_event(store.root, lead["id"], "Stop", {"last_assistant_message": "Waiting for explore."})
    store.update_task(TASK, lambda _: {
        **empty_state(TASK),
        "state": "in_progress",
        "workspace": {"branch": "feat/1", "path": str(project.root)},
        "attempts": [{"id": 1, "agent": "claude", "run": lead["id"], "started_at": AT}],
    }, "claim")
    all_tasks = task_catalog.catalog(ctx, sync=False)
    repo = snapshot.read(ctx, catalog=all_tasks)
    lead_why = app_why.explain_task(all_tasks[TASK], store.read_task(TASK), ctx, repo=repo, at=AT)
    assert lead_why["code"] == "working"

    # A stale unclosed subagent (> 45 min) no longer counts as running
    stale_at = "2026-12-28T23:00:00Z"
    runs.update(store.root, lead["id"], lambda r: r["subagents"][0].update(started="2026-12-28T20:00:00Z"))
    stale_repo = snapshot.read(ctx, catalog=all_tasks)
    stale_why = app_why.explain_task(all_tasks[TASK], store.read_task(TASK), ctx, repo=stale_repo, at=stale_at)
    assert stale_why["code"] == "agent_idle"

    # Idea-linked designer idle with an open subagent is seen by explain_changes too
    planning.add_idea(store.root, "New idea")
    designer = runs.create(store.root, {"kind": "idea", "id": "I-1"}, "designer", "claude", "p", str(project.root), "d")
    set_liveness(store.root, designer["id"], "alive")
    runs.record_event(store.root, designer["id"], "SubagentStart", {"agent_id": "sub-2", "agent_type": "critic"})
    runs.record_event(store.root, designer["id"], "Stop", {"last_assistant_message": "Waiting for critic."})
    planning._update(
        store.root, lambda d: d.__setitem__("designers", {"CHG-0012": {"idea": "I-1", "run": designer["id"]}})
    )
    design_file = project.root / ".factory" / "changes" / "CHG-0012" / "design.md"
    design_file.write_text(design_file.read_text(encoding="utf-8") + "\nEdited.\n", encoding="utf-8")
    [chg_why] = app_why.explain_changes([], ctx)
    assert chg_why["id"] == "CHG-0012"
    assert chg_why["why"]["code"] == "designing"
    assert chg_why["why"]["who"] == "agent"


def test_why_launch_failed_reviewer_says_window_never_opened():
    failed_rev = RunFact(id="r1", role="reviewer", state="ended", liveness="finished", end_reason="launch_failed")
    for state, extra in (("in_review", {}), ("to_merge", {"pr_number": 1})):
        w = explain_task(TaskFacts(id="CHG-1.1", change="CHG-1", state=state, review_status="reviewer_ended",
                                   reviewer_run=failed_rev, lead_run=_run("idle"), **extra), AT)
        assert w["code"] == "reviewer_ended"
        assert str(w["text"]) == "The reviewer's window never opened."


def test_why_latest_designer_prefers_change_over_idea(tmp_path):
    from swfactory.app import why as app_why
    from swfactory.store import runs

    state = tmp_path / "state"
    runs.create(state, {"kind": "idea", "id": "I-1"}, "designer", "claude", "p", str(tmp_path), "idea")
    change_run = runs.create(
        state, {"kind": "change", "id": "CHG-1"}, "designer", "codex", "p", str(tmp_path), "change"
    )
    index = runs.by_subject(state)
    fact = app_why._latest_designer(index, "CHG-1", "I-1", at=AT)
    assert fact is not None and fact.id == change_run["id"]


