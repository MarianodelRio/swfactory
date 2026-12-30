"""A review whose reviewer cannot run `review-complete` (an Antigravity sandbox, an agent that ends its turn
first): its launcher delivers the saved report, a stalled reviewer is told apart, and a finished review closes
its agent."""

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import TASK
from launcher_support import agent_command, fake_environment
from review_support import report_data
from test_review import working as working  # noqa: F401
from test_review_runs import ctx as ctx  # noqa: F401
from test_review_runs import reserve

from swfactory.app import task_context
from swfactory.app.agents import run_control
from swfactory.app.review import prompt as review_prompt
from swfactory.app.review import reviews
from swfactory.app.review import status as review_status
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import status as task_status
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError
from swfactory.store import paths, runs
from swfactory.store.state import TaskStore, iso
from swfactory.supervisor import launcher


def saved_report(ctx, started, text=None):
    """What the reviewer writes at the path its prompt names."""
    path = review_prompt.report_file(ctx.store.root, started["review_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text is not None else json.dumps(report_data(started["run"])))
    return path


def agent_of(ctx, started):
    return runs.read(ctx.store.root, started["run"]["agent_run"])


def make_idle(ctx, started, seconds=100, state="idle"):
    """The reviewer's agent went `state` `seconds` ago, with its launcher alive (this process)."""
    from launcher_support import set_liveness

    stamp = iso(datetime.now(UTC).timestamp() - seconds)
    set_liveness(ctx.store.root, started["run"]["agent_run"], "alive")
    return runs.update(ctx.store.root, started["run"]["agent_run"],
                       lambda r: r.update(agent_state=state, last_event_at=stamp))


def review_run(ctx, started):
    return next(r for r in ctx.store.read_task(TASK)["review_runs"] if r["id"] == started["review_id"])


# ---- the report goes where the sandbox can write

def test_prompt_names_the_report_file_and_its_folder_exists(ctx):
    started = reserve(ctx)
    path = review_prompt.report_file(ctx.store.root, started["review_id"])
    assert str(path.resolve()) in started["prompt"] and "end your turn" in started["prompt"]
    assert path.parent.is_dir() and path.parent.parent.name == "antigravity"


# ---- the launcher delivers

def test_a_review_id_is_short_enough_to_copy_without_mistakes(ctx):
    assert len(reserve(ctx, agent="antigravity")["review_id"]) == 8


def test_a_report_never_delivered_is_recorded_by_the_launcher_once(ctx):
    started = reserve(ctx)
    saved_report(ctx, started)
    agent = agent_of(ctx, started)
    assert reviews.deliver(ctx.store.root, agent) == "delivered"
    assert reviews.deliver(ctx.store.root, agent) == "over"  # a second look records nothing
    record = ctx.store.read_task(TASK)
    assert len(record["reviews"]) == 1 and record["reviews"][0]["verdict"] == "pass"
    assert review_run(ctx, started)["status"] == "completed"


def test_delivered_by_the_agent_and_then_by_the_launcher_it_counts_once(ctx):
    started = reserve(ctx)
    path = saved_report(ctx, started)
    reviews.complete(TASK, started["review_id"], path, ctx)
    assert reviews.deliver(ctx.store.root, agent_of(ctx, started)) == "over"
    assert len(ctx.store.read_task(TASK)["reviews"]) == 1


def test_an_invalid_report_is_recorded_as_a_reason_and_not_read_again(ctx):
    started = reserve(ctx)
    path = saved_report(ctx, started, "{not json")
    assert reviews.deliver(ctx.store.root, agent_of(ctx, started)) == "invalid"
    delivery = review_run(ctx, started)["delivery"]
    assert "JSON" in delivery["error"] and review_run(ctx, started)["status"] == "running"
    assert not ctx.store.read_task(TASK)["reviews"]
    ctx.store.update_task(TASK, lambda s: s, "touch")
    assert reviews.deliver(ctx.store.root, agent_of(ctx, started)) == "invalid"
    assert review_run(ctx, started)["delivery"] == delivery  # same file: not read again
    path.write_text(json.dumps(report_data(started["run"])))  # the agent fixed it and was spoken to later
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 5_000_000_000))
    assert reviews.deliver(ctx.store.root, agent_of(ctx, started)) == "delivered"


def test_no_file_and_a_cancelled_review_deliver_nothing(ctx):
    started = reserve(ctx)
    assert reviews.deliver(ctx.store.root, agent_of(ctx, started)) == "none"
    saved_report(ctx, started)
    reviews.cancel(TASK, started["review_id"], "not wanted", ctx)
    assert reviews.deliver(ctx.store.root, agent_of(ctx, started)) == "over"
    assert not ctx.store.read_task(TASK)["reviews"]


def test_supervise_waits_for_the_grace_and_asks_to_close_a_finished_review(ctx, monkeypatch):
    monkeypatch.setenv(reviews.DELIVERY_VARIABLE, "5")
    started = reserve(ctx)
    saved_report(ctx, started)
    working_agent = make_idle(ctx, started, seconds=1)
    assert reviews.supervise(ctx.store.root, working_agent) is False
    assert not ctx.store.read_task(TASK)["reviews"]  # idle for less than the grace
    idle = make_idle(ctx, started, seconds=10)
    assert reviews.supervise(ctx.store.root, idle) is False  # delivered now; closed after another grace
    assert review_run(ctx, started)["status"] == "completed"
    assert reviews.supervise(ctx.store.root, idle) is False
    ctx.store.update_task(TASK, lambda s: {**s, "review_runs": [
        {**r, "completed_at": iso(datetime.now(UTC).timestamp() - 10)} for r in s["review_runs"]]}, "age")
    assert reviews.supervise(ctx.store.root, idle) is True


def test_supervise_never_acts_on_a_lead(ctx):
    lead = runs.read(ctx.store.root, ctx.store.read_task(TASK)["attempts"][-1]["run"])
    assert reviews.supervise(ctx.store.root, lead, ended=True) is False


def test_supervise_waits_for_working_reviewer_until_idle_or_ceiling(ctx, monkeypatch):
    monkeypatch.setenv(reviews.DELIVERY_VARIABLE, "5")
    started = reserve(ctx)
    reviews.complete(TASK, started["review_id"], saved_report(ctx, started), ctx)
    ctx.store.update_task(TASK, lambda s: {**s, "review_runs": [
        {**r, "completed_at": iso(datetime.now(UTC).timestamp() - 10)} for r in s["review_runs"]]}, "age-10")
    working_agent = make_idle(ctx, started, seconds=1, state="working")
    assert reviews.supervise(ctx.store.root, working_agent) is False
    idle_agent = make_idle(ctx, started, seconds=1, state="idle")
    assert reviews.supervise(ctx.store.root, idle_agent) is True
    ctx.store.update_task(TASK, lambda s: {**s, "review_runs": [
        {**r, "completed_at": iso(datetime.now(UTC).timestamp() - 65)} for r in s["review_runs"]]}, "age-65")
    assert reviews.supervise(ctx.store.root, working_agent) is True
    ctx.store.update_task(TASK, lambda s: {**s, "review_runs": [
        {**r, "completed_at": iso(datetime.now(UTC).timestamp())} for r in s["review_runs"]]}, "age-0")
    assert reviews.supervise(ctx.store.root, working_agent, ended=True) is True
    ended_agent = make_idle(ctx, started, seconds=0, state="ended")
    assert reviews.supervise(ctx.store.root, ended_agent) is True


# ---- a mistyped id, a stalled reviewer

def test_a_wrong_review_id_names_the_open_one(ctx):
    started = reserve(ctx)
    with pytest.raises(FactoryError) as error:
        reviews.wait(TASK, "wrong-id", 0, ctx)
    assert error.value.code == "review_not_found" and started["review_id"] in error.value.next


def test_wait_returns_early_when_the_reviewer_went_idle_without_a_report(ctx):
    started = reserve(ctx)
    assert reviews.wait(TASK, started["review_id"], 0, ctx)["pending"] is True
    make_idle(ctx, started, seconds=100)
    answer = reviews.wait(TASK, started["review_id"], 30, ctx)
    assert answer["pending"] is False and "idle" in answer["stalled"]
    assert "review-cancel" in answer["next_step"] and started["review_id"] in answer["next_step"]
    task = task_catalog.catalog(ctx)[TASK]
    status = review_status.gates(task, ctx.store.read_task(TASK), task_context.task_config(ctx), ctx)
    assert status == {"review": "reviewer_ended"}
    assert "ended without a result" in task_status.next_step(
        {"state": "in_review", "reason": None, "id": TASK}, ctx.store.read_task(TASK), task,
        task_context.task_config(ctx), ctx)


def test_a_reviewer_that_ended_is_stalled_but_one_waiting_for_the_person_is_not(ctx):
    started = reserve(ctx)
    make_idle(ctx, started, seconds=100, state="waiting")
    answer = reviews.wait(TASK, started["review_id"], 0, ctx)
    assert answer["pending"] is True and "waits for the person" in answer["waiting_for_person"]
    agent_id = started["run"]["agent_run"]
    runs.update(ctx.store.root, agent_id, lambda r: r.update(
        status="finished", ended_at=iso(datetime.now(UTC).timestamp() - 100), end_reason="exited"))
    assert "ended" in reviews.wait(TASK, started["review_id"], 0, ctx)["stalled"]


def test_wait_delivers_a_valid_saved_report_instead_of_calling_it_stalled(ctx):
    started = reserve(ctx)
    saved_report(ctx, started)
    make_idle(ctx, started, seconds=100)
    answer = reviews.wait(TASK, started["review_id"], 30, ctx)
    assert answer["pending"] is False and answer["review"]["verdict"] == "pass" and "stalled" not in answer


def test_a_recent_idle_is_not_a_stall(ctx):
    started = reserve(ctx)
    make_idle(ctx, started, seconds=2)
    assert reviews.wait(TASK, started["review_id"], 0, ctx)["pending"] is True


# ---- closing the reviewer

def test_cancelling_a_review_stops_its_reviewer_and_never_the_lead(ctx, monkeypatch):
    stopped = []
    monkeypatch.setattr(run_control, "stop", lambda root, run_id: stopped.append(run_id) or True)
    started = reserve(ctx)
    lead_id = ctx.store.read_task(TASK)["attempts"][-1]["run"]
    reviews.cancel(TASK, started["review_id"], "not wanted", ctx)
    assert stopped == [started["run"]["agent_run"]] and lead_id not in stopped


def test_the_launcher_delivers_and_then_closes_a_reviewer_that_went_idle(ctx, tmp_path):
    """The whole path with a real launcher and the fake agent: it fires `Stop`, the report was saved and
    never delivered; the launcher records it, closes the agent and ends."""
    started = reserve(ctx, agent="claude")
    saved_report(ctx, started)
    agent_id = started["run"]["agent_run"]
    folder = tmp_path / "fire"
    folder.mkdir()
    (folder / "fire-1.json").write_text(json.dumps(["Stop", {}]))
    environment = fake_environment(ctx.store.root, FAKE_AGENT_FIRE=str(folder),
                                   **{reviews.DELIVERY_VARIABLE: "0.5"})
    process = subprocess.Popen(agent_command(agent_id), env=environment, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        process.wait(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
    agent = runs.read(ctx.store.root, agent_id)
    assert agent["status"] == "finished" and agent["end_reason"] == "stopped"
    record = ctx.store.read_task(TASK)
    assert len(record["reviews"]) == 1 and review_run(ctx, started)["status"] == "completed"
    lead = runs.read(ctx.store.root, record["attempts"][-1]["run"])
    assert lead["status"] != "finished" or lead["end_reason"] != "stopped"


def test_agent_run_hands_the_review_delivery_to_the_launcher(ctx, monkeypatch):
    """Forgetting it would stop review delivery without any error."""
    from swfactory.cli.dispatch import main

    seen = []
    monkeypatch.setattr(launcher, "run_agent", lambda *args: seen.append(args) or 0)
    assert main(["agent", "run", "--run", "r-1", "--repo", str(ctx.store.root.parent.parent)]) == 0
    [(_, run_id, supervise_review)] = seen
    assert run_id == "r-1" and supervise_review is reviews.supervise


def test_status_lists_agents_alive_whose_task_is_done(ctx, working):
    from launcher_support import set_liveness

    ctx.store.update_task(TASK, lambda s: {**s, "state": "done", "merged_at": iso(0)}, "test")
    lead_id = ctx.store.read_task(TASK)["attempts"][-1]["run"]
    set_liveness(ctx.store.root, lead_id, "alive")
    data, _ = task_status.status(ctx)
    assert [a["run"] for a in data["lingering_agents"]] == [lead_id]


# ---- Antigravity's sandbox

def sandboxed(repo, monkeypatch):
    """A worktree of a swfactory repository as Antigravity's sandbox shows it: nothing of the main checkout's
    `.factory` but empty folders, all of it read-only."""
    worktree = repo.add_worktree("task")
    (worktree / ".factory").mkdir()
    (worktree / ".factory" / "config.toml").write_text("schema_version = 1\n")
    monkeypatch.chdir(worktree)
    paths._MAIN.clear()
    real = os.access
    main = repo.root.resolve()
    monkeypatch.setattr(paths.os, "access", lambda path, mode: Path(path).resolve() != main and real(path, mode))
    return worktree


def test_a_sandboxed_worktree_says_state_unreachable(repo, monkeypatch, capsys):
    from swfactory.cli.dispatch import main

    sandboxed(repo, monkeypatch)
    with pytest.raises(FactoryError) as error:
        paths.require_state()
    assert error.value.code == "state_unreachable" and error.value.exit_code == EXIT_UNAVAILABLE
    assert "BypassSandbox" in error.value.next
    assert main(["task", "show", TASK, "--json"]) == EXIT_UNAVAILABLE
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "state_unreachable"


def test_a_branch_that_brings_swfactory_for_the_first_time_is_not_a_sandbox(repo, monkeypatch):
    worktree = repo.add_worktree("init")
    (worktree / ".factory").mkdir()
    (worktree / ".factory" / "config.toml").write_text("schema_version = 1\n")
    monkeypatch.chdir(worktree)
    paths.require_state()  # the main checkout has no configuration yet, but it can be written


def test_nothing_is_unreachable_in_the_main_checkout_nor_without_swfactory_nor_without_changes(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    paths.require_state()  # the main checkout
    worktree = repo.add_worktree("plain")
    monkeypatch.chdir(worktree)
    paths.require_state()  # a repository without swfactory
    (repo.root / ".factory").mkdir(exist_ok=True)
    (repo.root / ".factory" / "config.toml").write_text("schema_version = 1\n")
    (worktree / ".factory").mkdir()
    (worktree / ".factory" / "config.toml").write_text("schema_version = 1\n")
    paths.require_state()  # swfactory everywhere and no changes or state yet


def test_the_antigravity_lead_is_told_to_run_outside_the_sandbox_and_others_are_not(project, capsys):
    from swfactory.cli.dispatch import main

    assert main(["task", "claim", TASK]) == 0
    assert main(["task", "launch", TASK, "--agent", "antigravity", "--reviewer", "claude"]) == 0
    capsys.readouterr()
    store = TaskStore(project.root / ".factory/state")
    lead = runs.read(store.root, store.read_task(TASK)["attempts"][-1]["run"])
    assert "BypassSandbox: true" in lead["prompt"] and lead["prompt"].startswith("/factory-build")


def test_wait_returns_stalled_with_reason_when_reviewer_hits_account_error(ctx):
    started = reserve(ctx)
    agent_id = started["run"]["agent_run"]
    runs.record_event(ctx.store.root, agent_id, "StopFailure", {
        "error": "billing_error", "last_assistant_message": "Billing is past due",
    })
    answer = reviews.wait(TASK, started["review_id"], 0, ctx)
    assert answer["pending"] is False
    assert "cannot use your account: Billing is past due" in answer["stalled"]
    assert "review-cancel" in answer["next_step"]
    assert "task review" in answer["next_step"] and "--agent" in answer["next_step"]


def test_wait_returns_stalled_window_never_opened_on_launch_failed(ctx):
    started = reserve(ctx)
    agent_id = started["run"]["agent_run"]
    runs.update(ctx.store.root, agent_id,
                lambda r: r.update(status="finished", end_reason="launch_failed", ended_at="2026-12-29T12:00:00Z"))
    answer = reviews.wait(TASK, started["review_id"], 0, ctx)
    assert answer["pending"] is False
    assert answer["stalled"] == "the reviewer's window never opened"
    assert "window never opened" in answer["next_step"]

