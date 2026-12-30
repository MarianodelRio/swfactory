import shutil
from pathlib import Path

import pytest
from conftest import FOLDER, TASK, build_once, cli
from launcher_support import FakeLauncher, set_liveness
from test_claim_launch import orca_calls

from swfactory.app.task import status as task_status
from swfactory.cli.dispatch import main
from swfactory.domain.task_states import transition
from swfactory.store import runs
from swfactory.store.state import TaskStore


@pytest.fixture
def working(project, capsys, tmp_path, snapshots, monkeypatch):  # noqa: F811
    def build():
        assert main(["task", "claim", TASK]) == 0
        assert main(["task", "launch", TASK, "--agent", "claude", "--reviewer", "claude"]) == 0

    build_once(snapshots, "working-recover", tmp_path, monkeypatch, project.root, build)
    capsys.readouterr()
    state = project.root / ".factory" / "state"
    set_liveness(state, TaskStore(state).read_task(TASK)["attempts"][-1]["run"], "alive")  # its launcher runs
    return project


def lead_run(store):
    return store.read_task(TASK)["attempts"][-1]["run"]


@pytest.fixture
def store(working):
    return TaskStore(working.root / ".factory" / "state")


def status(capsys):
    code, out = cli(capsys, "status")
    assert code == 0, out
    return out["data"]


def task_in(data, task=TASK):
    return next(t for t in data["tasks"] if t["id"] == task)


def test_status_summary_and_task_details(working, store, capsys):
    cli(capsys, "task", "checkpoint", TASK, "--done", "model", "--next", "tests")
    data = status(capsys)
    assert data["summary"]["tasks"] == {"in_progress": 1, "pending": 1}
    assert data["summary"]["awaiting_approval"] == []
    task = task_in(data)
    assert task["agent"] == "claude"
    assert task["liveness"] == "alive"
    assert task["last_checkpoint"]["next"] == "tests"
    assert task["acceptance"] == {"verified": 0, "deferred": 0, "total": 2}
    assert task["next_step"] == "tests"
    assert task_in(data, "CHG-0012-02")["reason"] == "waiting for CHG-0012-01 to be done"


def test_finished_session_without_submit_is_interrupted(working, store, fake_orca, capsys):
    set_liveness(store.root, lead_run(store), "finished")
    data = status(capsys)
    assert task_in(data)["state"] == "interrupted"
    assert store.read_task(TASK)["state"] == "interrupted"
    assert task_in(data)["card"]["state"] == "Stopped"
    card = orca_calls(fake_orca, "worktree set")[-1]
    assert card[card.index("--comment") + 1] == "Interrupted: use /factory-status"


def test_session_finished_during_review_is_interrupted(working, store, fake_orca, capsys):
    store.update_task(TASK, lambda s: transition(s, "submit"), "submit")
    assert task_in(status(capsys))["liveness"] == "alive"
    set_liveness(store.root, lead_run(store), "finished")
    data = status(capsys)
    assert task_in(data)["state"] == "interrupted"
    assert store.read_task(TASK)["state"] == "interrupted"


def test_unknown_liveness_is_never_dead(working, store, fake_orca, capsys):
    set_liveness(store.root, lead_run(store), "unknown")
    data = status(capsys)
    assert task_in(data)["liveness"] == "unknown"
    assert store.read_task(TASK)["state"] == "in_progress"


def test_a_long_time_without_checkpoint_is_still_working(working, store, capsys):
    store.update_task(TASK, lambda s: {**s, "last_checkpoint": {"at": "2020-01-01T00:00:00Z", "done": ["x"],
                                                                "next": "y"}}, "old")
    data = status(capsys)
    assert task_in(data)["state"] == "in_progress"
    assert task_in(data)["card"]["state"] == "Working"


def test_deleted_workspace_is_a_broken_link(working, store, fake_orca, capsys):
    shutil.rmtree(Path(store.read_task(TASK)["workspace"]["path"]), ignore_errors=True)
    data = status(capsys)
    assert task_in(data)["broken_link"] is True
    assert task_in(data)["why"]["code"] == "workspace_missing"
    assert task_in(data)["card"]["state"] == "Stopped"


def test_status_without_orca_is_still_viewable(working, fake_orca, capsys, monkeypatch):
    monkeypatch.setenv("ORCA_ENVIRONMENT", "remote")
    data = status(capsys)
    assert task_in(data)["liveness"] == "alive"  # from the run, not from Orca
    assert task_in(data)["state"] == "in_progress"


def test_awaiting_approval_and_blocked_have_their_cards(working, capsys):
    cli(capsys, "task", "block", TASK, "--reason", "needs a decision")
    folder = working.root / ".factory/changes/CHG-0013"
    folder.mkdir()
    approved = (working.root / ".factory/changes/CHG-0012/design.md").read_text()
    (folder / "design.md").write_text(approved.replace("CHG-0012", "CHG-0013"))
    data = status(capsys)
    assert data["summary"]["awaiting_approval"] == ["CHG-0013"]
    assert next(c for c in data["changes"] if c["id"] == "CHG-0013")["card"]["state"] == "Design ready"
    assert task_in(data)["card"]["state"] == "Stopped"
    assert "needs a decision" in task_in(data)["card"]["cause"]


def test_a_design_with_problems_is_still_in_design(working, capsys):
    """It cannot be approved, so `status` does not ask for approval: the same rule as the board."""
    folder = working.root / ".factory/changes/CHG-0013"
    folder.mkdir()
    (folder / "design.md").write_text("# CHG-0013 — Next\n")
    data = status(capsys)
    assert data["summary"]["awaiting_approval"] == []
    change = next(c for c in data["changes"] if c["id"] == "CHG-0013")
    assert change["why"]["code"] == "designer_closed"
    assert change["card"]["button"] != "approve"


def test_recover_inspects_without_changing_anything(working, store, fake_orca, capsys):
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    (workspace / "wip.py").write_text("half done\n")
    set_liveness(store.root, lead_run(store), "finished")
    code, out = cli(capsys, "task", "recover", TASK)
    assert code == 0, out
    data = out["data"]
    assert data["liveness"] == "finished"
    assert "?? wip.py" in data["git_status"]
    assert data["missing_acceptance"] == ["AC-01", "AC-02"]
    assert "new agent" in data["proposal"]
    record = store.read_task(TASK)
    assert record["state"] == "interrupted"  # detected, but no new attempt without --confirm
    assert len(record["attempts"]) == 1


def test_recover_confirm_opens_a_new_attempt_and_keeps_files(working, store, fake_orca, capsys):
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    (workspace / "wip.py").write_text("half done\n")
    set_liveness(store.root, lead_run(store), "finished")
    code, out = cli(capsys, "task", "recover", TASK, "--confirm")
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["state"] == "in_progress"
    assert [a["id"] for a in record["attempts"]] == [1, 2]
    assert record["attempts"][0]["result"] == "interrupted"
    assert record["attempts"][0]["ended_at"]
    assert record["attempts"][1]["agent"] is None
    assert store.read_claim(TASK)["attempt"] == 2
    assert (workspace / "wip.py").read_text() == "half done\n"
    assert len(orca_calls(fake_orca, "terminal create")) == 1  # nothing relaunched
    assert "swfactory task launch" in out["data"]["next_step"]


def test_recover_with_a_live_session_only_proposes_continuing(working, capsys):
    _, out = cli(capsys, "task", "recover", TASK)
    assert "continue" in out["data"]["proposal"]
    code, out = cli(capsys, "task", "recover", TASK, "--confirm")
    assert (code, out["error"]["code"]) == (3, "session_alive")


def test_recover_with_unknown_liveness_needs_the_person(working, store, fake_orca, capsys):
    set_liveness(store.root, lead_run(store), "unknown")
    _, out = cli(capsys, "task", "recover", TASK)
    assert out["data"]["liveness"] == "unknown"
    assert "cannot say" in out["data"]["proposal"]
    code, _ = cli(capsys, "task", "recover", TASK, "--confirm")
    assert code == 0
    assert [a["result"] for a in store.read_task(TASK)["attempts"]] == ["interrupted", None]


def test_recover_a_finished_task(working, store, capsys):
    store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "x")
    code, out = cli(capsys, "task", "recover", TASK, "--confirm")
    assert (code, out["error"]["code"]) == (3, "invalid_transition")


def test_a_blocked_task_can_change_agent(working, store, fake_orca, capsys):
    """The lead ran out of quota and its terminal is still open: the person hands it to another one."""
    cli(capsys, "task", "block", TASK, "--reason", "codex is out of quota")
    _, out = cli(capsys, "task", "recover", TASK)
    assert (out["data"]["state"], out["data"]["blocked_reason"]) == ("blocked", "codex is out of quota")
    assert out["data"]["previous_agent"]["agent"] == "claude"
    assert "--replace" in out["data"]["proposal"]
    code, out = cli(capsys, "task", "recover", TASK, "--confirm")
    assert (code, out["error"]["code"]) == (3, "session_alive")
    assert "--replace" in out["error"]["message"]
    run_id = lead_run(store)
    with FakeLauncher(store.root, run_id, refuse_stop=True) as launcher:  # an agent that will not stop
        code, out = cli(capsys, "task", "recover", TASK, "--confirm", "--replace")
        assert (code, out["error"]["code"]) == (3, "session_alive") and "did not stop" in out["error"]["message"]
        assert [r["command"] for r in launcher.requests] == ["stop"]
    assert store.read_task(TASK)["state"] == "blocked"
    with FakeLauncher(store.root, run_id) as launcher:
        code, out = cli(capsys, "task", "recover", TASK, "--confirm", "--replace")
        assert code == 0, out
        assert [r["command"] for r in launcher.requests] == ["stop"] and launcher.requests[0]["token"] == "t"
    assert runs.liveness(runs.read(store.root, run_id)) == "finished"  # the old lead is stopped, not just replaced
    record = store.read_task(TASK)
    assert (record["state"], record["blocked_reason"]) == ("in_progress", None)
    assert [a["result"] for a in record["attempts"]] == ["replaced", None]
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "codex")
    assert code == 0, out


def test_a_blocked_task_with_a_closed_terminal_needs_no_replace(working, store, fake_orca, capsys):
    cli(capsys, "task", "block", TASK, "--reason", "stuck")
    set_liveness(store.root, lead_run(store), "finished")
    assert cli(capsys, "task", "recover", TASK, "--confirm")[0] == 0


def test_a_design_change_block_is_not_recovered(working, store, capsys):
    design = working.root / FOLDER / "design.md"
    design.write_text(design.read_text() + "\nOne more note.\n")
    code, out = cli(capsys, "task", "recover", TASK, "--confirm", "--replace")
    assert (code, out["error"]["code"]) == (3, "invalid_transition")
    assert "approve the design again" in out["error"]["message"]


def test_working_on_a_blocked_task_says_how_to_unblock(working, capsys):
    cli(capsys, "task", "block", TASK, "--reason", "paused by hand")
    code, out = cli(capsys, "task", "checkpoint", TASK, "--done", "x", "--next", "y")
    assert (code, out["error"]["code"]) == (3, "invalid_transition")
    assert f"swfactory task unblock {TASK}" in out["error"]["message"]


def test_recover_with_a_broken_link(working, store, fake_orca, capsys):
    set_liveness(store.root, lead_run(store), "finished")
    shutil.rmtree(Path(store.read_task(TASK)["workspace"]["path"]), ignore_errors=True)
    _, out = cli(capsys, "task", "recover", TASK)
    assert out["data"]["broken_link"] is True
    code, out = cli(capsys, "task", "recover", TASK, "--confirm")
    assert (code, out["error"]["code"]) == (3, "workspace_missing")


def test_recover_after_an_interrupted_review_keeps_the_reviews(working, store, fake_orca, capsys):
    store.update_task(TASK, lambda s: transition(s, "submit"), "submit")
    review = {"type": "quality", "reviewer": "claude-subagent", "round": 1, "commit": "abc1234",
              "verdict": "pass", "findings": [], "at": "2026-01-01T00:00:00Z"}
    store.update_task(TASK, lambda s: {**s, "reviews": [review]}, "review")
    set_liveness(store.root, lead_run(store), "finished")
    _, out = cli(capsys, "task", "recover", TASK)
    assert out["data"]["state"] == "interrupted"
    assert out["data"]["reviews"] == [{"type": "quality", "round": 1, "verdict": "pass", "commit": "abc1234"}]
    code, _ = cli(capsys, "task", "recover", TASK, "--confirm")
    assert code == 0
    record = store.read_task(TASK)
    assert record["state"] == "in_progress"  # the new lead verifies and reviews again
    assert record["reviews"] == [review]


def test_recover_during_review_with_unknown_liveness(working, store, fake_orca, capsys):
    store.update_task(TASK, lambda s: transition(s, "submit"), "submit")
    set_liveness(store.root, lead_run(store), "unknown")
    assert task_in(status(capsys))["state"] == "in_review"
    code, _ = cli(capsys, "task", "recover", TASK, "--confirm")
    assert code == 0
    assert store.read_task(TASK)["state"] == "in_progress"


def test_a_task_from_before_runs_has_unknown_liveness(working, store, capsys):
    store.update_task(TASK, lambda s: s["attempts"][-1].update(run=None, terminal="term_old", operation_id="op") or s,
                      "old")
    assert task_in(status(capsys))["liveness"] == "unknown"
    assert store.read_task(TASK)["state"] == "in_progress"
    code, out = cli(capsys, "task", "recover", TASK)
    assert code == 0 and out["data"]["liveness"] == "unknown"


def test_recover_ends_a_run_that_never_started(working, store, capsys):
    set_liveness(store.root, lead_run(store), "unknown")  # launch unconfirmed: its launcher may still come
    code, _ = cli(capsys, "task", "recover", TASK, "--confirm")
    assert code == 0
    ended = runs.read(store.root, store.read_task(TASK)["attempts"][0]["run"])
    assert (ended["status"], ended["end_reason"]) == ("finished", "launch_failed")


def test_a_spawn_failure_on_disk_frees_the_attempt(project, monkeypatch, capsys):
    store = TaskStore(project.root / ".factory" / "state")
    cli(capsys, "task", "claim", TASK)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("swfactory.store.runs.put_prompt", broken)
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code != 0 and out["error"]["code"] == "launch_failed"
    assert store.read_task(TASK)["attempts"][0]["agent"] is None  # nothing stuck as already_launched


def test_status_reports_non_utf8_design_as_design_invalid(project, capsys):
    folder = project.root / ".factory" / "changes" / "CHG-0012-broken"
    design_file = project.root / ".factory" / "changes" / "CHG-0012" / "design.md"
    if not design_file.exists():
        folder.mkdir(exist_ok=True)
        design_file = folder / "design.md"
    design_file.write_bytes("# CHG-0012 — Reservas de ma\u00f1ana\n".encode("cp1252"))
    code, out = cli(capsys, "status")
    assert code != 0
    assert out["error"]["code"] == "design_invalid"
    assert "design.md" in out["error"]["message"]


def test_next_step_takes_the_lead_run_from_the_index_it_is_given(working, store, monkeypatch):
    set_liveness(store.root, lead_run(store), "finished")
    index = runs.by_subject(store.root)
    monkeypatch.setattr(runs, "read", lambda *a, **k: pytest.fail("the run is read again"))
    row = {"state": "in_progress", "reason": None}
    step = task_status.next_step(row, store.read_task(TASK), {"id": TASK}, {}, None, run_index=index)  # type: ignore[arg-type]
    assert step == f"its lead agent ended: swfactory task resume {TASK}, or recover it"
