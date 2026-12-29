"""A completed review is told to the task's lead when it is alive and idle."""

import pytest
from conftest import TASK
from launcher_support import set_liveness
from test_review import MAJOR
from test_review import working as working  # noqa: F401
from test_review_runs import ctx as ctx  # noqa: F401
from test_review_runs import report, reserve

from swfactory.app import why
from swfactory.app.agents import run_control
from swfactory.app.review import reviews
from swfactory.app.task import catalog as task_catalog
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError
from swfactory.domain import card
from swfactory.store import runs


@pytest.fixture
def sent(monkeypatch):
    """The commands that reach a launcher's control channel."""
    commands = []

    def control(run, cmd, text=None, timeout=None, **fields):
        commands.append({"run": run["id"], "cmd": cmd, "text": text, **fields})
        return {"ok": True, "run": run}

    monkeypatch.setattr(run_control, "control", control)
    return commands


def lead(ctx, state="idle", liveness="alive"):
    run_id = ctx.store.read_task(TASK)["attempts"][-1]["run"]
    set_liveness(ctx.store.root, run_id, liveness)
    runs.update(ctx.store.root, run_id, lambda r: r.update(agent_state=state, session_id="s-1"))
    return run_id


def complete(ctx, tmp_path, **kwargs):
    started = reserve(ctx)
    path = report(tmp_path, started, **kwargs)
    return started, path, reviews.complete(TASK, started["review_id"], path, ctx)


def test_an_idle_lead_is_told_once_that_the_review_passed(ctx, tmp_path, sent):
    run_id = lead(ctx)
    started, path, _ = complete(ctx, tmp_path)
    reviews.complete(TASK, started["review_id"], path, ctx)  # the same report again
    assert [(c["run"], c["cmd"], c["kind"], c["by"]) for c in sent] == [(run_id, "reply", "note", "swfactory")]
    assert f"swfactory task finish {TASK}" in sent[0]["text"] and "passed" in sent[0]["text"]


def test_an_idle_lead_is_told_the_findings_to_fix(ctx, tmp_path, sent):
    lead(ctx)
    complete(ctx, tmp_path, verdict="fail", findings=[MAJOR])
    assert len(sent) == 1
    assert "1 major" in sent[0]["text"] and f"swfactory task review {TASK}" in sent[0]["text"]


@pytest.mark.parametrize(("state", "liveness"),
                         [("working", "alive"), ("waiting", "alive"), ("asking", "alive"), ("idle", "finished")])
def test_a_busy_or_ended_lead_is_not_messaged(ctx, tmp_path, sent, state, liveness):
    lead(ctx, state, liveness)
    complete(ctx, tmp_path)
    assert sent == []


def test_a_failing_reply_does_not_fail_the_review(ctx, tmp_path, monkeypatch):
    lead(ctx)

    def unreachable(*args, **kwargs):
        raise FactoryError("run_unreachable", "gone", EXIT_UNAVAILABLE)

    monkeypatch.setattr(run_control, "control", unreachable)
    _, _, (data, warnings) = complete(ctx, tmp_path)
    assert data["review"]["verdict"] == "pass"
    assert any("lead" in line and "run_unreachable" in line for line in warnings)


def test_with_no_lead_alive_the_card_calls_the_person(ctx, tmp_path, sent):
    lead(ctx, liveness="finished")
    complete(ctx, tmp_path)
    shown = why.explain_task(task_catalog.catalog(ctx)[TASK], ctx.store.read_task(TASK), ctx)
    assert shown["text"] == "The review passed and no agent is working on it."
    assert card.card(shown, "copilot", "task")["notify"] is True


@pytest.mark.parametrize(("state", "verdict", "command"), [
    ("to_merge", "pass", "task publish"), ("to_merge", "fail", "task rework"), ("blocked", "fail", "the person"),
])
def test_the_note_says_the_next_step_of_each_state(state, verdict, command):
    record = {"state": state, "blocked_reason": "review_not_converging"}
    note = reviews._result_note(TASK, record, {"verdict": verdict, "findings": []})
    assert command in note and TASK in note
