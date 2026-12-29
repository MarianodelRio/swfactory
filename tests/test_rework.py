"""`swfactory task rework`: the person requests changes on a finished (`to_merge`) task."""

import contextlib
import json
import shutil
from pathlib import Path

import pytest
from conftest import TASK, cli, git
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_publish import done as finished  # noqa: F401

from swfactory.app.task import cards as task_cards
from swfactory.core.output import FactoryError


def rework(capsys, feedback="Rename the recurrence rule to weekly_rule"):
    return cli(capsys, "task", "rework", TASK, "--feedback", feedback)


def test_rework_opens_a_new_attempt(finished, capsys):  # noqa: F811
    store = finished["store"]
    store.update_task(TASK, lambda s: {**s, "attempts": [{**s["attempts"][-1], "agent": "codex", "reviewer": "claude",
                                                          "model": "m1", "effort": "high"}]}, "x")
    before = store.read_task(TASK)
    code, out = rework(capsys)
    assert code == 0, out
    data = out["data"]
    assert (data["state"], data["attempt"], data["round"]) == ("in_progress", 2, 1)
    assert data["previous"] == {"agent": "codex", "model": "m1", "effort": "high", "reviewer": "claude",
                                "reviewer_model": None, "reviewer_effort": None}
    assert data["next_step"].startswith(f"swfactory task launch {TASK} --agent")
    record = store.read_task(TASK)
    assert record["state"] == "in_progress"
    assert [a["id"] for a in record["attempts"]] == [1, 2]
    assert record["attempts"][0]["result"] == "rework" and record["attempts"][0]["ended_at"]
    new = record["attempts"][1]
    assert (new["agent"], new["model"], new["effort"], new["reviewer"]) == ("codex", "m1", "high", "claude")
    assert new["run"] is None and "operation_id" not in new and new["ended_at"] is None
    entry = record["rework"][0]
    assert entry["round"] == 1 and entry["attempt"] == 2
    assert entry["feedback"] == "Rename the recurrence rule to weekly_rule"
    assert entry["commit"] == before["commits"][-1]
    assert store.read_claim(TASK) is not None
    assert record["reviews"] == before["reviews"]


def test_feedback_is_masked(finished, capsys):  # noqa: F811
    secret = "api_key=sk-abcdefghijklmnopqrstuvwxyz0123456789"
    assert rework(capsys, f"use {secret} in the config")[0] == 0
    assert "abcdefghijklmnopqrstuvwxyz0123456789" not in json.dumps(finished["store"].read_task(TASK)["rework"])


def test_launch_works_for_the_new_attempt_and_second_round(finished, fake_orca, capsys):  # noqa: F811
    store = finished["store"]
    assert rework(capsys)[0] == 0
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["attempts"][1]["agent"] == "claude" and record["attempts"][0]["result"] == "rework"
    # the lead finishes again (simulated), then the person asks for more
    store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "x")
    store.release_claim(TASK)
    code, out = rework(capsys, "and one more thing")
    assert code == 0, out
    assert (out["data"]["round"], out["data"]["attempt"]) == (2, 3)
    assert out["data"]["previous"]["agent"] == "claude"
    assert [r["round"] for r in store.read_task(TASK)["rework"]] == [1, 2]


def test_card_says_changes_were_requested(finished, capsys):  # noqa: F811
    store = finished["store"]
    assert rework(capsys, "x" * 200)[0] == 0
    assert task_cards.card_detail(store.read_task(TASK)) == "changes requested: " + "x" * 80
    store.update_task(TASK, lambda s: {**s, "last_checkpoint": {"at": "9999-01-01T00:00:00Z", "done": ["a"],
                                                                "next": "doing it"}}, "x")
    assert task_cards.card_detail(store.read_task(TASK)) == "doing it"


def test_status_shows_rework(finished, capsys):  # noqa: F811
    assert rework(capsys)[0] == 0
    code, out = cli(capsys, "status")
    row = next(t for t in out["data"]["tasks"] if t["id"] == TASK)
    assert row["rework"][0]["round"] == 1


def test_refused_when_not_to_merge(finished, capsys):  # noqa: F811
    assert rework(capsys)[0] == 0
    code, out = rework(capsys)
    assert (code, out["error"]["code"]) == (3, "invalid_transition")


@pytest.mark.parametrize("feedback", ["", "   "])
def test_empty_feedback(finished, capsys, feedback):  # noqa: F811
    code, out = rework(capsys, feedback)
    assert (code, out["error"]["code"]) == (2, "feedback_missing")
    assert finished["store"].read_task(TASK)["state"] == "to_merge"


def test_feedback_too_long(finished, capsys):  # noqa: F811
    code, out = rework(capsys, "x" * 4001)
    assert (code, out["error"]["code"]) == (2, "usage_error")


def test_already_merged(finished, capsys):  # noqa: F811
    repo, store = finished["repo"], finished["store"]
    git("merge", "-q", "--no-ff", "-m", "merge", store.read_task(TASK)["workspace"]["branch"], cwd=repo.root)
    code, out = rework(capsys)
    assert (code, out["error"]["code"]) == (3, "already_merged")
    assert "merged" in out["error"]["message"]


def test_already_merged_by_pull_request(finished, fake_gh, capsys):  # noqa: F811
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, state="MERGED", mergedAt="2026-10-20T10:00:00Z")
    code, out = rework(capsys)
    assert (code, out["error"]["code"]) == (3, "already_merged")


def test_workspace_missing(finished, fake_orca, capsys):  # noqa: F811
    shutil.rmtree(Path(finished["store"].read_task(TASK)["workspace"]["path"]), ignore_errors=True)
    code, out = rework(capsys)
    assert (code, out["error"]["code"]) == (3, "workspace_missing")
    assert finished["store"].read_claim(TASK) is None
    assert finished["store"].read_task(TASK)["state"] == "to_merge"


def test_requires_feedback_flag(finished, capsys):  # noqa: F811
    code, out = cli(capsys, "task", "rework", TASK)
    assert (code, out["error"]["code"]) == (2, "usage_error")


def test_launch_after_rework_overrides_the_inherited_choice_once(finished, capsys):  # noqa: F811
    store = finished["store"]
    assert rework(capsys)[0] == 0
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 0, out
    assert store.read_task(TASK)["attempts"][1]["agent"] == "claude"
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "codex")
    assert code != 0 and out["error"]["code"] == "already_launched"


def test_failed_launch_after_rework_keeps_the_inherited_choice(finished, monkeypatch, capsys):  # noqa: F811
    store = finished["store"]
    assert rework(capsys)[0] == 0
    before = store.read_task(TASK)["attempts"][1]

    def refused(*args, **kwargs):
        raise FactoryError("orca_failed", "refused")

    monkeypatch.setattr("swfactory.adapters.orca.open_terminal", refused)
    assert cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "codex")[0] != 0
    assert store.read_task(TASK)["attempts"][1] == before


def test_ctrl_c_while_reworking_leaves_no_claim(finished, monkeypatch, capsys):  # noqa: F811
    from swfactory.store.state import TaskStore

    update = TaskStore.update_task

    def interrupted(self, task_id, apply, event, *args, **kwargs):
        if event == "rework":
            raise KeyboardInterrupt
        return update(self, task_id, apply, event, *args, **kwargs)

    monkeypatch.setattr(TaskStore, "update_task", interrupted)
    with contextlib.suppress(KeyboardInterrupt, json.JSONDecodeError):  # `main` turns it into an exit code
        rework(capsys)
    assert finished["store"].read_claim(TASK) is None
