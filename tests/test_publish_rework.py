"""A rework cannot slip in while a task is being merged, and a record that moved under a merge says so."""

from conftest import TASK
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import publish_merge
from test_publish import done as finished  # noqa: F401
from test_publish_ci import merges
from test_publish_ci import opened as opened  # noqa: F401

from swfactory.app.task import landing
from swfactory.app.task import merges as task_merges
from swfactory.app.task import recover as task_recover
from swfactory.cli.spec import task_context
from swfactory.core.output import FactoryError


def during_ci_wait(monkeypatch, action):
    """Run `action` while the merge waits for CI, which then passes."""
    def wait(*args, **kwargs):
        action()
        return {"status": "passed", "failed": [], "pending": []}, ""

    monkeypatch.setattr(landing, "_wait_for_ci", wait)


def test_rework_is_refused_while_the_merge_waits_for_ci(opened, fake_gh, monkeypatch):
    refused = []

    def rework():
        try:
            task_recover.rework(TASK, "change it", task_context())
        except FactoryError as exc:
            refused.append((exc.code, exc.next))

    during_ci_wait(monkeypatch, rework)
    _, out = publish_merge()
    wanted = f"wait for it to finish, then check it with swfactory task show {TASK}"
    assert set(refused) == {("publish_running", wanted)}
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert opened["store"].read_task(TASK)["state"] == "done"


def test_a_record_changed_under_publish_is_not_merged(opened, fake_gh, monkeypatch):
    store = opened["store"]
    during_ci_wait(monkeypatch, lambda: store.update_task(
        TASK, lambda s: {**s, "state": "in_progress", "attempts": [*s["attempts"], {**s["attempts"][-1], "id": 2}]},
        "rework"))
    _, out = publish_merge()
    assert (out["data"]["merged"], out["data"]["reason"]) == (False, "task_changed")
    assert "in_progress" in out["data"]["next_step"]
    assert not merges(fake_gh)
    assert "merge_failed" not in store.read_task(TASK)


def test_a_merge_the_record_cannot_take_is_reported(opened):
    store = opened["store"]
    store.update_task(TASK, lambda s: {**s, "state": "in_progress"}, "rework")
    warnings = task_merges.apply_merge(TASK, "to_merge", True, "2026-10-20T10:00:00Z", False, task_context())
    assert any("merged" in w and "in_progress" in w for w in warnings)
    assert store.read_task(TASK)["state"] == "in_progress"


def test_a_merge_someone_else_recorded_is_not_reported(opened):
    ctx = task_context()
    task_merges.apply_merge(TASK, "to_merge", True, "2026-10-20T10:00:00Z", False, ctx)
    assert task_merges.apply_merge(TASK, "to_merge", True, "2026-10-20T10:00:00Z", False, ctx) == []
