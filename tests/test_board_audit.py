"""Who did it: `by` on task events, `who`/`via` in the History timeline and the board's action log."""

from __future__ import annotations

import json

import pytest
from conftest import TASK
from test_board import home, live, post, run_page  # noqa: F401 (home and live are fixtures)

from swfactory.app.design import planning
from swfactory.board import server, timeline
from swfactory.store.state import TaskStore

TOKEN_LIKE = "ghp_" + "a1b2c3d4e5" * 3


def events(state_dir, task=TASK):
    path = state_dir / f"{task}.events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def keep(state):
    return state


@pytest.mark.parametrize(("run", "actor", "expected"), [
    (None, None, {"via": "cli"}),
    ("run-1", None, {"via": "agent", "run": "run-1"}),
    ("run-1", {"via": "board"}, {"via": "board"}),
])
def test_events_record_who_did_them(tmp_path, monkeypatch, run, actor, expected):
    monkeypatch.delenv("SWFACTORY_RUN", raising=False)
    if run:
        monkeypatch.setenv("SWFACTORY_RUN", run)
    store = TaskStore(tmp_path, actor)
    store.update_task(TASK, keep, "note")
    assert events(tmp_path)[-1]["by"] == expected
    assert store.rebuild_from_events(TASK)["task"] == TASK


def test_the_actor_is_masked(tmp_path, monkeypatch):
    monkeypatch.setenv("SWFACTORY_RUN", TOKEN_LIKE)
    TaskStore(tmp_path).update_task(TASK, keep, "note")
    assert TOKEN_LIKE not in (tmp_path / f"{TASK}.events.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize(("event", "by", "role", "via"), [
    ("block", None, "person", None),
    ("resume", None, "lead", None),
    ("block", {"via": "agent", "run": "r"}, "lead", "agent"),
    ("resume", {"via": "cli"}, "person", "cli"),
    ("launch", {"via": "board"}, "person", "board"),
    ("resume", {"via": "board_sync"}, "lead", "board_sync"),
    ("review", {"via": "launcher"}, "reviewer", "launcher"),
    ("review", {"via": "agent", "run": "r"}, "reviewer", "agent"),
])
def test_timeline_says_who(tmp_path, event, by, role, via):
    TaskStore(tmp_path).update_task(TASK, keep, "claim")
    line = {"at": "2026-01-01T00:00:00Z", "event": event, "state": {"task": TASK}}
    if by:
        line["by"] = by
    (tmp_path / f"{TASK}.events.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    step = timeline.task_timeline(tmp_path, TASK)["rounds"][0]["steps"][0]
    assert step["who"]["role"] == role
    assert step.get("via") == via
    if role == "person":
        assert step["who"]["provider"] is None


def test_board_actions_are_stamped_and_logged(live, monkeypatch):  # noqa: F811
    url, token, state = live

    def set_todo(_task, _remove, ctx):
        ctx.store.update_task(TASK, lambda s: {**s, "blocked_reason": "planned"}, "todo")
        return {}, []

    monkeypatch.setattr(planning, "set_todo", set_todo)
    TaskStore(state).update_task(TASK, keep, "claim")
    status, _ = post(url + server.TODO_TASK[1:], {
        "task": TASK, "group": f"g\n{TOKEN_LIKE}", "keep": True, "change": "x" * 500,
        "feedback": "private words", "note": "private words", "title": "private words"}, token)
    assert status == 200
    assert events(state)[-1]["by"] == {"via": "board"}
    status, _ = post(url + server.TODO_TASK[1:], {}, token)
    assert status != 200
    log = (state / "board.log").read_text(encoding="utf-8")
    ok, failed = [line for line in log.splitlines() if " action " in line]
    assert f"action POST {server.TODO_TASK} task={TASK} " in ok
    assert ok.endswith("status=200 ok")
    assert "keep=true" in ok and "change=" + "x" * 80 + " " in ok and "x" * 81 not in ok
    assert "private" not in log and TOKEN_LIKE not in log and token not in log
    assert "feedback" not in log and "title" not in log
    assert f"status={status} code=" in failed
    assert "GET" not in log


@pytest.mark.integration
def test_history_shows_from_board(tmp_path):
    run_page(tmp_path, """
const steps = [{ what: "Resumed", via: "board" }, { what: "Unblocked", via: "cli" }, { what: "Old line" }];
ui.timelines["CHG-0001-01"] = { rounds: [{ round: 1, steps }] };
const walk = (el) => (typeof el === "string" ? [] : [el, ...el.children.flatMap(walk)]);
const found = walk(timeline({ id: "CHG-0001-01" })).filter((e) => String(e.attrs.class || "") === "what");
const texts = found.map((e) => e.textContent);
if (!texts[0].includes("from board")) throw new Error("no 'from board': " + texts[0]);
if (texts.slice(1).some((t) => t.includes("from board"))) throw new Error("extra 'from board'");
""")
