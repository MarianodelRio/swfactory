# ruff: noqa: F811  (the imported `project` fixture is used by name as a test argument)
import json

import pytest
from test_claim_launch import TASK, cli, orca_calls, project  # noqa: F401

from swfactory import orca, planning
from swfactory.output import FactoryError


@pytest.fixture
def state(project):
    return project.root / ".factory" / "state"


def planning_file(state):
    return json.loads((state / "planning.json").read_text())


def test_missing_file_is_empty_defaults(state):
    data = planning.read(state)
    assert data == {"schema_version": 1, "next_idea": 1, "ideas": [], "groups": {}, "todo": []}
    assert not (state / "planning.json").exists()


def test_add_list_and_drop_ideas(project, state, capsys):
    code, out = cli(capsys, "idea", "add", "  Import bookings\n from   Google\tCalendar  ")
    assert code == 0, out
    assert out["data"]["id"] == "I-1"
    assert out["data"]["text"] == "Import bookings from Google Calendar"
    assert out["data"]["state"] == "open" and out["data"]["designing"] is None
    assert out["data"]["created_at"].endswith("Z")
    cli(capsys, "idea", "add", "Second")
    _, listed = cli(capsys, "idea", "list")
    assert [i["id"] for i in listed["data"]["ideas"]] == ["I-1", "I-2"]
    assert planning_file(state)["schema_version"] == 1
    code, out = cli(capsys, "idea", "drop", "1")
    assert code == 0 and out["data"] == {"dropped": "I-1"}
    cli(capsys, "idea", "add", "Third")  # ids are never reused
    assert [i["id"] for i in planning.read(state)["ideas"]] == ["I-2", "I-3"]
    assert planning_file(state)["next_idea"] == 4


def test_drop_accepts_all_spellings(state):
    for _ in range(3):
        planning.add_idea(state, "x")
    for spelling in ("3", "i-2", "I-1"):
        planning.drop_idea(state, spelling)
    assert planning.read(state)["ideas"] == []


@pytest.mark.parametrize("text", ["", "   \n ", "x" * 301])
def test_idea_text_is_validated(state, text):
    with pytest.raises(FactoryError) as caught:
        planning.add_idea(state, text)
    assert caught.value.code == "usage_error" and caught.value.exit_code == 2


def test_idea_length_counts_after_collapsing(state):
    idea, _ = planning.add_idea(state, "ab  \n" * 100)  # 500 raw characters, 299 once collapsed
    assert idea["text"] == " ".join(["ab"] * 100)
    assert len(idea["text"]) == 299


def test_unknown_idea(project, capsys):
    code, out = cli(capsys, "idea", "drop", "9")
    assert code == 3 and out["error"]["code"] == "idea_not_found"


def test_idea_is_masked_on_disk(state):
    secret = "ghp_" + "z" * 36
    planning.add_idea(state, f"use token {secret} for sync")
    assert secret not in (state / "planning.json").read_text()


def test_corrupted_file(project, state, capsys):
    state.mkdir(parents=True, exist_ok=True)
    (state / "planning.json").write_text("{nope")
    code, out = cli(capsys, "idea", "list")
    assert code == 1 and out["error"]["code"] == "planning_corrupted"
    assert "planning.json" in out["error"]["message"]
    (state / "planning.json").write_text("[]")
    with pytest.raises(FactoryError) as caught:
        planning.read(state)
    assert caught.value.code == "planning_corrupted"


def test_unknown_keys_are_kept(state):
    state.mkdir(parents=True, exist_ok=True)
    (state / "planning.json").write_text(json.dumps({"schema_version": 1, "future": {"a": 1}}))
    planning.add_idea(state, "keep")
    assert planning_file(state)["future"] == {"a": 1}


def test_groups_set_clear_and_unknown(project, state, capsys):
    code, out = cli(capsys, "design", "group", "CHG-0012", "  Phase 2 · Calendar ")
    assert code == 0, out
    assert out["data"] == {"change": "CHG-0012", "group": "Phase 2 · Calendar"}
    assert planning_file(state)["groups"] == {"CHG-0012": "Phase 2 · Calendar"}
    code, out = cli(capsys, "design", "group", "CHG-0012", "--clear")
    assert code == 0 and out["data"] == {"change": "CHG-0012", "group": None}
    assert planning_file(state)["groups"] == {}
    code, out = cli(capsys, "design", "group", "CHG-0099", "x")
    assert code == 3 and out["error"]["code"] == "change_not_found"


def test_group_name_is_validated(project, capsys):
    code, out = cli(capsys, "design", "group", "CHG-0012")
    assert code == 2 and out["error"]["code"] == "usage_error"
    code, out = cli(capsys, "design", "group", "CHG-0012", "x" * 61)
    assert code == 2 and out["error"]["code"] == "usage_error"
    code, out = cli(capsys, "design", "group", "CHG-0012", "a\nb")
    assert code == 2 and out["error"]["code"] == "usage_error"


def test_todo_add_idempotent_remove(project, state, capsys):
    code, out = cli(capsys, "task", "todo", TASK)
    assert code == 0, out
    assert out["data"] == {"task": TASK, "todo": True}
    cli(capsys, "task", "todo", TASK)
    assert planning.todo_ids(state) == [TASK]
    code, out = cli(capsys, "task", "todo", TASK, "--remove")
    assert code == 0 and out["data"] == {"task": TASK, "todo": False} and out["warnings"] == []
    code, out = cli(capsys, "task", "todo", TASK, "--remove")
    assert code == 0 and out["warnings"]
    assert planning.todo_ids(state) == []


def test_todo_unknown_and_started(project, capsys):
    code, out = cli(capsys, "task", "todo", "CHG-0099-01")
    assert code == 3 and out["error"]["code"] == "task_not_found"
    cli(capsys, "task", "claim", TASK)
    code, out = cli(capsys, "task", "todo", TASK)
    assert code == 3 and out["error"]["code"] == "task_started"
    assert "already in_progress" in out["error"]["message"]


def test_todo_needs_a_valid_approval(project, capsys):
    design = next((project.root / ".factory" / "changes").glob("CHG-0012*/design.md"))
    design.write_text(design.read_text() + "\nEdited after approval.\n")
    code, out = cli(capsys, "task", "todo", TASK)
    assert code == 3 and out["error"]["code"] == "task_not_approved"


def test_prune_todo(state):
    state.mkdir(parents=True, exist_ok=True)
    (state / "planning.json").write_text(json.dumps({"todo": ["A", "B", "C"]}))
    planning.prune_todo(state, lambda task: task != "B")
    assert planning.todo_ids(state) == ["A", "C"]


def test_prune_without_file_writes_nothing(state):
    planning.prune_todo(state, lambda task: False)
    assert not (state / "planning.json").exists()


def test_design_idea_launches_in_the_main_checkout(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "Import bookings\nfrom Calendar")
    code, out = cli(capsys, "idea", "design", "1", "--agent", "claude", "--model", "opus", "--effort", "high")
    assert code == 0, out
    launch = orca_calls(fake_orca, "agent launch")[0]
    assert launch[launch.index("--worktree") + 1] == f"path:{project.root}"
    assert launch[launch.index("--prompt") + 1] == ("/factory-design Import bookings from Calendar "
                                                    "(board idea I-1: reserve the change with --idea I-1)")
    assert launch[launch.index("--agent") + 1] == "claude"
    assert out["data"]["terminal"] and out["data"]["agent"] == "claude"
    assert out["data"]["message"].startswith("design started")
    idea = planning_file(state)["ideas"][0]
    assert idea["state"] == "designing"
    assert idea["designing"]["terminal"] == out["data"]["terminal"]
    assert set(idea["designing"]) == {"agent", "model", "terminal", "started_at"}
    code, out = cli(capsys, "idea", "design", "1", "--agent", "claude")
    assert code == 3 and out["error"]["code"] == "idea_designing"
    assert len(orca_calls(fake_orca, "agent launch")) == 1


def test_design_idea_stays_open_when_orca_fails(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "An idea")
    fake_orca.fail("agent launch", code="launch_failed", message="no terminal")
    code, out = cli(capsys, "idea", "design", "I-1", "--agent", "codex")
    assert code == 5 and "no terminal" in out["error"]["message"]
    assert planning_file(state)["ideas"][0]["state"] == "open"


def test_design_idea_needs_an_agent_and_an_idea(project, capsys):
    cli(capsys, "idea", "add", "An idea")
    code, out = cli(capsys, "idea", "design", "1")
    assert code == 2 and out["error"]["code"] == "agent_missing"
    code, out = cli(capsys, "idea", "design", "7", "--agent", "claude")
    assert code == 3 and out["error"]["code"] == "idea_not_found"


def test_launch_agent_in_takes_any_selector(project, fake_orca):
    orca.launch_agent("ws1", "claude", "hi", None, None)
    orca.launch_agent_in("path:/somewhere", "claude", "hi", None, None)
    first, second = orca_calls(fake_orca, "agent launch")
    assert first[first.index("--worktree") + 1] == "id:ws1"
    assert second[second.index("--worktree") + 1] == "path:/somewhere"


def test_focus_terminal_switches(project, fake_orca):
    fake_orca.respond("terminal switch", {"id": "fake", "ok": True, "result": {"switched": True}, "_meta": {}})
    orca.focus_terminal("term_9")
    call = orca_calls(fake_orca, "terminal switch")[0]
    assert call[call.index("--terminal") + 1] == "term_9"
    assert "--json" in call
    assert "terminal switch" not in orca.REQUIRED


def test_reserving_a_change_for_an_idea_retires_it(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "Import bookings from Calendar")
    cli(capsys, "idea", "add", "Dark theme")
    assert cli(capsys, "idea", "design", "1", "--agent", "codex")[0] == 0
    code, out = cli(capsys, "design", "register", "--slug", "calendar-import", "--idea", "I-1")
    assert code == 0 and out["warnings"] == [], out
    change = out["data"]["change"]
    data = planning_file(state)
    assert [i["id"] for i in data["ideas"]] == ["I-2"]
    assert (data["designers"][change]["agent"], data["designers"][change]["idea"]) == ("codex", "I-1")
    code, out = cli(capsys, "design", "register", "--slug", "other-thing", "--idea", "I-9")
    assert code == 0 and "not retired" in out["warnings"][0]  # the reservation itself never fails
    assert cli(capsys, "design", "register", change, "--idea", "I-2")[0] == 2
