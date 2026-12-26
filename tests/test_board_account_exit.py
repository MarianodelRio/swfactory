from types import SimpleNamespace

import pytest
from conftest import TASK, build_once, cli, set_home
from launcher_support import set_liveness

from swfactory.app import task_context
from swfactory.board import collect
from swfactory.store import runs
from swfactory.store.state import TaskStore
from swfactory.supervisor import launcher


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    set_home(monkeypatch, path)
    return path


@pytest.fixture
def working(project, capsys, tmp_path, snapshots, monkeypatch):  # noqa: F811
    def build():
        config = project.root / ".factory" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("[board]\nidle_minutes = 1\n")
        cli(capsys, "task", "claim", TASK)
        cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "claude")

    build_once(snapshots, "working-account-exit", tmp_path, monkeypatch, project.root, build)
    set_liveness(project.root / ".factory" / "state", lead_run(project), "alive")
    return project


def lead_run(repo):
    return TaskStore(repo.root / ".factory" / "state").read_task(TASK)["attempts"][-1]["run"]


def finish_lead(repo, reason, returncode=1):
    state_dir = repo.root / ".factory" / "state"
    run = runs.read(state_dir, lead_run(repo))
    assert run is not None
    sup = launcher.Supervisor(state_dir, run, grace=0)
    sup.child = SimpleNamespace(returncode=returncode)
    sup.finish(reason)


def collect_task(repo, home):
    ctx = task_context.Context(repo.root, TaskStore(repo.root / ".factory" / "state"))
    return next(t for t in collect.collect(ctx, home)["tasks"] if t["id"] == TASK)


def test_account_error_stays_visible_after_process_exits(working, home):
    state_dir = working.root / ".factory" / "state"
    runs.record_event(state_dir, lead_run(working), "StopFailure", {
        "error": "oauth_org_not_allowed",
        "last_assistant_message": "Org not allowed",
    })
    finish_lead(working, "exited")

    task = collect_task(working, home)
    assert task["liveness"] == "finished"
    assert task["runs"][0]["state"] == "ended"
    assert task["attention"] == {
        "kind": "agent_account",
        "text": "Claude cannot use your account: Org not allowed. Fix the account, or continue with another agent",
        "msg": {
            "key": "{name} cannot use your account: {detail}. Fix the account, or continue with another agent",
            "params": {"name": "Claude", "detail": "Org not allowed"},
        },
    }


def test_normal_exit_without_account_error_shows_lead_closed(working, home):
    state_dir = working.root / ".factory" / "state"
    runs.record_event(state_dir, lead_run(working), "UserPromptSubmit", {})
    finish_lead(working, "exited", returncode=0)

    task = collect_task(working, home)
    assert task["liveness"] == "finished"
    assert task["runs"][0]["state"] == "ended"
    assert task["attention"]["kind"] == "lead_closed"


def test_account_error_stopped_by_user_shows_lead_closed(working, home):
    state_dir = working.root / ".factory" / "state"
    runs.record_event(state_dir, lead_run(working), "StopFailure", {
        "error": "oauth_org_not_allowed",
        "last_assistant_message": "Org not allowed",
    })
    finish_lead(working, "stopped", returncode=0)

    task = collect_task(working, home)
    assert task["liveness"] == "finished"
    assert task["attention"]["kind"] == "lead_closed"


def test_account_error_exited_beats_interrupted_state(working, home):
    state_dir = working.root / ".factory" / "state"
    runs.record_event(state_dir, lead_run(working), "StopFailure", {
        "error": "billing_error",
        "last_assistant_message": "Billing issue",
    })
    finish_lead(working, "exited")

    def mark_interrupted(record):
        record["state"] = "interrupted"
        return record

    TaskStore(state_dir).update_task(TASK, mark_interrupted, "interrupt")

    task = collect_task(working, home)
    assert task["state"] == "interrupted"
    assert task["attention"]["kind"] == "agent_account"
