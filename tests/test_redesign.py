# ruff: noqa: F811  (the imported fixtures are used by name as test arguments)
import json

import pytest
from conftest import TASK, cli
from launcher_support import make_run, set_liveness

from swfactory.app.agents import replies, run_control, spawn
from swfactory.app.design import design, planning
from swfactory.core.output import FactoryError
from swfactory.domain import task_states
from swfactory.store import runs
from swfactory.store.state import TaskStore


@pytest.fixture
def store(project):
    return TaskStore(project.root / ".factory" / "state")


@pytest.fixture
def claimed(project, store, capsys):
    cfg = project.root / ".factory" / "config.toml"
    cfg.write_text('[agents]\nlead = "claude"\n', encoding="utf-8")
    cli(capsys, "task", "claim", TASK)
    return project


def _fake_spawn(monkeypatch, state_dir, project_root):
    started = []

    def fake_start(root, spec, opener):
        run = runs.create_run(root, spec)
        runs.update(root, run["id"], lambda r: r.update(terminal={"opener": "manual", "ref": None}))
        started.append((run, spec.prompt))
        return runs.read(root, run["id"])

    monkeypatch.setattr(spawn, "start", fake_start)
    return started


def test_redesign_without_known_designer_starts_fresh_run(claimed, store, monkeypatch, capsys):
    started = _fake_spawn(monkeypatch, store.root, claimed.root)
    code, out = cli(capsys, "task", "redesign", TASK, "--reason", "Add timezone field to API")
    assert code == 0, out
    data = out["data"]
    assert data["task"] == TASK
    assert data["state"] == "blocked"
    assert data["reason"] == "design_change_requested"
    assert data["designer"]["opener"] == "manual"
    assert "command" in data["designer"]

    record = store.read_task(TASK)
    assert record["state"] == "blocked"
    assert record["blocked_reason"] == "design_change_requested"
    assert record["blocked_detail"] == "Add timezone field to API"
    assert record["blocked_from"] == "in_progress"

    assert len(started) == 1
    run, prompt = started[0]
    assert run["cwd"] == str(claimed.root)
    assert run["role"] == "designer"
    assert prompt.splitlines()[0] == f"/factory-design revise CHG-0012: requested by {TASK}: Add timezone field to API"
    assert "Write to the person in English" in prompt


def test_redesign_from_blocked_preserves_blocked_from(claimed, store, monkeypatch, capsys):
    _fake_spawn(monkeypatch, store.root, claimed.root)
    cli(capsys, "task", "block", TASK, "--reason", "Missing timezone", "--suggest", "change_design")
    code, out = cli(capsys, "task", "redesign", TASK, "--reason", "Specify timezone")
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["state"] == "blocked"
    assert record["blocked_reason"] == "design_change_requested"
    assert record["blocked_detail"] == "Specify timezone"
    assert record["blocked_from"] == "in_progress"
    assert "blocked_suggestion" not in record


def test_redesign_with_a_known_designer_asks_it(claimed, store, monkeypatch, capsys):
    # Register an idea->change designer run
    idea, _ = planning.add_idea(store.root, "Timezone support")
    run = runs.create(store.root, {"kind": "idea", "id": idea["id"]}, "designer", "claude", "brief",
                      str(claimed.root), "design")
    planning.retire_idea(store.root, idea["id"], "CHG-0012")
    calls = []

    def fake_ask(ctx, change, run, text):
        calls.append((change, text))
        return {"run": run["id"], "mode": "restarted", "change": change}

    monkeypatch.setattr(planning, "_ask_designer", fake_ask)
    code, out = cli(capsys, "task", "redesign", TASK, "--reason", "Clarify DST")
    assert code == 0, out
    assert calls == [("CHG-0012", f"CHG-0012 is approved; {TASK}'s lead asks for this change: Clarify DST")]
    assert out["data"]["designer"]["run"] == run["id"]


@pytest.mark.parametrize("reason", ["", "   \n ", "x" * 4001])
def test_redesign_invalid_text_is_usage_error(claimed, capsys, reason):
    code, out = cli(capsys, "task", "redesign", TASK, "--reason", reason)
    assert code == 2
    assert out["error"]["code"] == "usage_error"


def test_redesign_with_known_designer_checks_composed_length_up_front(claimed, store, monkeypatch, capsys):
    idea, _ = planning.add_idea(store.root, "Timezone support")
    runs.create(store.root, {"kind": "idea", "id": idea["id"]}, "designer", "claude", "brief",
                str(claimed.root), "design")
    planning.retire_idea(store.root, idea["id"], "CHG-0012")
    monkeypatch.setattr(planning, "_ask_designer", lambda *args: pytest.fail("_ask_designer should not be called"))

    code, out = cli(capsys, "task", "redesign", TASK, "--reason", "x" * (run_control.REPLY_LIMIT - 10))
    assert code == 2
    assert out["error"]["code"] == "usage_error"


def test_redesign_rejects_usage_limit_block(claimed, store, capsys):
    store.update_task(TASK, lambda s: task_states.transition(s, "block", reason="usage_limit"), "block")
    code, out = cli(capsys, "task", "redesign", TASK, "--reason", "Change it")
    assert code == 3
    assert out["error"]["code"] == "invalid_transition"


def test_redesign_rejects_rejected_change(claimed, store, capsys):
    folder = claimed.root / ".factory" / "changes" / "CHG-0012"
    (folder / "rejection.json").write_text('{"change": "CHG-0012"}\n', encoding="utf-8")
    code, out = cli(capsys, "task", "redesign", TASK, "--reason", "Change it")
    assert code == 3
    assert out["error"]["code"] == "task_not_found"  # a rejected change has no tasks to work on


def test_the_unchanged_design_does_not_lift_a_requested_change(claimed, store, monkeypatch, capsys):
    _fake_spawn(monkeypatch, store.root, claimed.root)
    cli(capsys, "task", "redesign", TASK, "--reason", "Add field")
    design_file = claimed.root / ".factory" / "changes" / "CHG-0012" / "design.md"
    original = design_file.read_text()
    for text in (original, original + "\nAn edit.\n", original):  # nothing, an edit, then the edit undone
        design_file.write_text(text)
        assert cli(capsys, "design", "show", "CHG-0012")[0] == 0
        assert cli(capsys, "task", "show", TASK)[0] == 0
        record = store.read_task(TASK)
        assert (record["state"], record["blocked_reason"]) == ("blocked", "design_change_requested")
        assert not record["notes"] and "lead_told" not in record


def test_reapproval_continues_live_lead_and_records_history(claimed, store, monkeypatch, capsys):
    _fake_spawn(monkeypatch, store.root, claimed.root)
    cli(capsys, "task", "redesign", TASK, "--reason", "Add field")

    # Attach an alive lead run to the task
    lead_run = make_run(store.root, claimed.root)
    set_liveness(store.root, lead_run["id"], "alive")
    store.update_task(TASK, lambda s: {**s, "attempts": [{**s["attempts"][0], "run": lead_run["id"]}]}, "test_lead")

    sent_calls = []

    def fake_send(root, context, run_id, text, kind="answer", by="cli", expect=None):
        sent_calls.append((run_id, text, kind, by))
        return {"run": run_id, "mode": "restarted"}

    monkeypatch.setattr(replies, "send", fake_send)

    # Edit design.md and re-approve
    design_file = claimed.root / ".factory" / "changes" / "CHG-0012" / "design.md"
    claimed.commit(".factory/changes/CHG-0012/design.md", design_file.read_text() + "\nUpdated.\n", "edit design")

    _, warnings = design.approve(
        "CHG-0012", claimed.root / ".factory" / "changes", "approve CHG-0012", "chat", claimed.root, store,
    )
    assert not any("lead_not_told" in w for w in warnings)
    record = store.read_task(TASK)
    assert record["state"] == "in_progress"
    assert "blocked_detail" not in record
    expected_text = (
        "The design of CHG-0012 was changed and approved again. "
        "Read it again (swfactory design show CHG-0012), then continue this task."
    )
    assert sent_calls == [(lead_run["id"], expected_text, "note", "swfactory")]
    events = [json.loads(line)["event"] for line in store._events(TASK).read_text().splitlines()]
    assert "lead_told" in events


def test_reapproval_notes_dead_lead(claimed, store, monkeypatch, capsys):
    _fake_spawn(monkeypatch, store.root, claimed.root)
    cli(capsys, "task", "redesign", TASK, "--reason", "Add field")

    design_file = claimed.root / ".factory" / "changes" / "CHG-0012" / "design.md"
    claimed.commit(".factory/changes/CHG-0012/design.md", design_file.read_text() + "\nUpdated.\n", "edit design")

    _, warnings = design.approve(
        "CHG-0012", claimed.root / ".factory" / "changes", "approve CHG-0012", "chat", claimed.root, store,
    )
    assert not any("lead_not_told" in w for w in warnings)
    record = store.read_task(TASK)
    assert record["state"] == "in_progress"
    expected_text = (
        "The design of CHG-0012 was changed and approved again. "
        "Read it again (swfactory design show CHG-0012), then continue this task."
    )
    assert any(n["text"] == expected_text for n in record["notes"])


def test_reapproval_send_failure_is_warning(claimed, store, monkeypatch, capsys):
    _fake_spawn(monkeypatch, store.root, claimed.root)
    cli(capsys, "task", "redesign", TASK, "--reason", "Add field")

    lead_run = make_run(store.root, claimed.root)
    set_liveness(store.root, lead_run["id"], "alive")
    store.update_task(TASK, lambda s: {**s, "attempts": [{**s["attempts"][0], "run": lead_run["id"]}]}, "test_lead")

    def fail_send(*args, **kwargs):
        raise FactoryError("agent_not_reachable", "boom", 3)

    monkeypatch.setattr(replies, "send", fail_send)

    design_file = claimed.root / ".factory" / "changes" / "CHG-0012" / "design.md"
    claimed.commit(".factory/changes/CHG-0012/design.md", design_file.read_text() + "\nUpdated.\n", "edit design")

    _, warnings = design.approve(
        "CHG-0012", claimed.root / ".factory" / "changes", "approve CHG-0012", "chat", claimed.root, store,
    )
    assert f"lead_not_told: {TASK}" in warnings
    assert store.read_task(TASK)["state"] == "in_progress"
