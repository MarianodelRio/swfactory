"""A task waiting on a dependency the Pilot holds explains the hold the same way everywhere (#612)."""

from __future__ import annotations

from conftest import TASK
from test_board import collect, home, working  # noqa: F401

from swfactory.app import snapshot, task_context
from swfactory.app.design import planning
from swfactory.app.pilot import facts as pilot_facts
from swfactory.app.task import show as task_show
from swfactory.app.task import status as task_status
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore

DEP = TASK  # CHG-0012-01
DEPENDENT = "CHG-0012-02"  # depends_on: [CHG-0012-01]
AT = "2026-12-27T12:00:00Z"
EXPECTED_NEXT = f"{DEP}: The pilot could not start it: no space"


def _ctx(repo) -> task_context.Context:
    return task_context.Context(repo.root, TaskStore(repo.root / ".factory" / "state"))


def _hold_ready_dep(repo) -> task_context.Context:
    ctx = _ctx(repo)
    planning.set_todo(DEP, False, ctx)
    planning.set_todo(DEPENDENT, False, ctx)

    def apply(state: dict) -> dict:
        state["mode"] = "autopilot"
        state["held"] = {
            DEP: {"action": "start", "code": "ready_to_start", "error": "no space", "at": AT},
        }
        return state

    store_pilot.update(ctx.store.root, apply)
    return ctx


def test_board_has_hold_on_dependency_and_status_matches(project, home) -> None:  # noqa: F811
    ctx = _hold_ready_dep(project)

    board_rows = {r["id"]: r for r in collect(project, home)["tasks"]}
    status_data, _ = task_status.status(ctx, full=False)
    status_rows = {r["id"]: r for r in status_data["tasks"]}

    # On the board, both the held task and its dependent reflect the hold.
    assert board_rows[DEP]["why"]["code"] == "pilot_held"
    assert board_rows[DEPENDENT]["why"]["code"] == "waiting_dependency"
    assert board_rows[DEPENDENT]["why"]["next"] == EXPECTED_NEXT
    assert board_rows[DEPENDENT]["why"]["since"] == AT

    # In `status`, the held task itself shows `pilot_held`, so its dependent must agree.
    assert status_rows[DEP]["why"]["code"] == "pilot_held"
    assert status_rows[DEPENDENT]["why"]["next"] == EXPECTED_NEXT
    assert status_rows[DEPENDENT]["why"]["since"] == AT


def test_task_show_brief_and_full_match_board(project, home) -> None:  # noqa: F811
    ctx = _hold_ready_dep(project)

    brief = task_show.brief_task(DEPENDENT, ctx)
    full = task_show.show_task(DEPENDENT, ctx)

    assert (brief["why"]["next"], full["why"]["next"]) == (EXPECTED_NEXT, EXPECTED_NEXT)
    assert (brief["why"].get("since"), full["why"]["since"]) == (AT, AT)


def test_pilot_facts_used_by_pilot_status_matches_board(project, home) -> None:  # noqa: F811
    ctx = _hold_ready_dep(project)
    pilot_state = store_pilot.read(ctx.store.root)
    repo = snapshot.read(ctx)

    facts = pilot_facts.collect_facts(ctx, pilot_state, repo=repo)
    by_id = {t.id: t for t in facts.tasks}
    assert by_id[DEP].why_code == "pilot_held"
    assert by_id[DEPENDENT].why_code == "waiting_dependency"
    assert DEP in by_id[DEPENDENT].why_text


def test_held_usage_limit_dependency_who_matches_board(working, home) -> None:  # noqa: F811
    """When the held dependency would otherwise have who != 'person', `who` also diverges."""
    ctx = _ctx(working)
    ctx.store.update_task(
        DEP,
        lambda s: {
            **s,
            "state": "blocked",
            "blocked_reason": "usage_limit",
            "limit": {"provider": "claude", "resets_at": "2099-01-01T00:00:00Z", "seen_at": AT},
        },
        "test",
    )

    def apply(state: dict) -> dict:
        state["mode"] = "autopilot"
        state["held"] = {
            DEP: {"action": "resume", "code": "usage_limit", "error": "boom", "at": AT},
        }
        return state

    store_pilot.update(ctx.store.root, apply)

    board_dep = next(r for r in collect(working, home)["tasks"] if r["id"] == DEPENDENT)
    status_data, _ = task_status.status(ctx, full=False)
    status_dep = next(r for r in status_data["tasks"] if r["id"] == DEPENDENT)

    assert board_dep["why"]["who"] == "person"
    assert board_dep["why"]["next"] == f"{DEP}: The pilot could not resume it: boom"
    assert status_dep["why"]["who"] == "person"
    assert status_dep["why"]["next"] == f"{DEP}: The pilot could not resume it: boom"
