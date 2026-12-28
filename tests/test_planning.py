# ruff: noqa: F811  (the imported `project` fixture is used by name as a test argument)
import json

import pytest
from conftest import TASK, cli
from test_claim_launch import orca_calls

from swfactory.adapters import orca
from swfactory.app import planning
from swfactory.core.output import FactoryError
from swfactory.store import runs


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
    assert out["data"]["text"] == "Import bookings\nfrom Google Calendar"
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


@pytest.mark.parametrize("text", ["", "   \n ", "x" * 1001])
def test_idea_text_is_validated(state, text):
    with pytest.raises(FactoryError) as caught:
        planning.add_idea(state, text)
    assert caught.value.code == "usage_error" and caught.value.exit_code == 2


def test_idea_length_counts_after_collapsing(state):
    idea, _ = planning.add_idea(state, "ab  \n" * 300)  # 1500 raw characters, 899 once collapsed
    assert idea["text"] == "\n".join(["ab"] * 300)
    assert len(idea["text"]) == 899


def test_unknown_idea(project, capsys):
    code, out = cli(capsys, "idea", "drop", "9")
    assert code == 3 and out["error"]["code"] == "idea_not_found"


def test_idea_is_masked_on_disk(state):
    secret = "ghp_" + "z" * 36
    planning.add_idea(state, f"use token {secret} for sync")
    assert secret not in (state / "planning.json").read_text()


def test_idea_add_with_origin_and_list(project, state, capsys):
    code, out = cli(capsys, "idea", "add", "--from", "12.1", "--file", "cache.py:88",
                    "--title", "Stale cache", "Drop stale cache")
    assert code == 0, out
    assert out["data"]["origin"] == {"task": "CHG-12.1", "file": "cache.py:88"}

    code, out2 = cli(capsys, "idea", "add", "--from", "CHG-12.2", "--title", "A test", "Missing test")
    assert code == 0, out2
    assert out2["data"]["origin"] == {"task": "CHG-12.2"}

    code, out3 = cli(capsys, "idea", "add", "Plain idea")
    assert code == 0, out3
    assert "origin" not in out3["data"]

    # Old ideas without origin still load alongside new ones
    code, listed = cli(capsys, "idea", "list")
    assert code == 0, listed
    by_id = {i["id"]: i for i in listed["data"]["ideas"]}
    assert by_id["I-1"]["origin"] == {"task": "CHG-12.1", "file": "cache.py:88"}
    assert by_id["I-2"]["origin"] == {"task": "CHG-12.2"}
    assert "origin" not in by_id["I-3"]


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


@pytest.mark.allow_unknown_record_keys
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
    assert planning.read(state)["todo"] == [TASK]
    code, out = cli(capsys, "task", "todo", TASK, "--remove")
    assert code == 0 and out["data"] == {"task": TASK, "todo": False} and out["warnings"] == []
    code, out = cli(capsys, "task", "todo", TASK, "--remove")
    assert code == 0 and out["warnings"]
    assert planning.read(state)["todo"] == []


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
    assert planning.read(state)["todo"] == ["A", "C"]


def test_prune_without_file_writes_nothing(state):
    planning.prune_todo(state, lambda task: False)
    assert not (state / "planning.json").exists()


def test_design_idea_launches_in_the_main_checkout(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "Import bookings\nfrom Calendar")
    code, out = cli(capsys, "idea", "design", "1", "--agent", "claude")
    assert code == 0, out
    launch = orca_calls(fake_orca, "terminal create")[0]
    assert launch[launch.index("--worktree") + 1] == f"path:{project.root}"
    assert launch[launch.index("--title") + 1] == "I-1 · design"
    run = runs.read(state, out["data"]["run"])
    assert run["prompt"].startswith("/factory-design Import bookings\nfrom Calendar "
                                    "(board idea I-1: reserve the change with --idea I-1)")
    assert "Write to the person in English" in run["prompt"]
    assert (run["provider"], run["role"], run["subject"], run["cwd"]) == (
        "claude", "designer", {"kind": "idea", "id": "I-1"}, str(project.root))
    assert out["data"]["terminal"] == run["terminal"]["ref"] and out["data"]["agent"] == "claude"
    assert out["data"]["message"].startswith("design started")
    idea = planning_file(state)["ideas"][0]
    assert idea["state"] == "designing"
    assert idea["designing"]["run"] == run["id"]
    assert set(idea["designing"]) == {"agent", "model", "run", "started_at"}
    code, out = cli(capsys, "idea", "design", "1", "--agent", "claude")
    assert code == 3 and out["error"]["code"] == "idea_designing"
    assert len(orca_calls(fake_orca, "terminal create")) == 1


def test_design_idea_restarts_when_designer_ended(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "Import bookings")
    code, out = cli(capsys, "idea", "design", "1", "--agent", "claude")
    assert code == 0, out
    first_run = out["data"]["run"]
    runs.update(state, first_run, lambda r: r.update(status="finished", end_reason="stopped"))
    code, out2 = cli(capsys, "idea", "design", "1", "--agent", "codex")
    assert code == 0, out2
    assert out2["data"]["run"] != first_run
    assert planning_file(state)["ideas"][0]["designing"]["run"] == out2["data"]["run"]
    assert planning_file(state)["ideas"][0]["designing"]["agent"] == "codex"


def test_design_idea_stays_open_when_orca_fails(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "An idea")
    fake_orca.fail("terminal create", code="launch_failed", message="no terminal")
    code, out = cli(capsys, "idea", "design", "I-1", "--agent", "codex")
    assert code == 5 and "no terminal" in out["error"]["message"]
    assert planning_file(state)["ideas"][0]["state"] == "open"


def test_design_idea_needs_an_agent_and_an_idea(project, capsys):
    cli(capsys, "idea", "add", "An idea")
    code, out = cli(capsys, "idea", "design", "1")
    assert code == 2 and out["error"]["code"] == "agent_missing"
    code, out = cli(capsys, "idea", "design", "7", "--agent", "claude")
    assert code == 3 and out["error"]["code"] == "idea_not_found"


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


def test_idea_add_with_and_without_title(project, state, capsys):
    code, out = cli(capsys, "idea", "add", "Long dictated description", "--title", "  Calendar sync  ")
    assert code == 0, out
    assert out["data"]["title"] == "Calendar sync"
    assert out["data"]["text"] == "Long dictated description"
    code, out = cli(capsys, "idea", "add", "No title here", "--title", "   ")
    assert code == 0, out
    assert out["data"]["title"] is None
    for bad in ("line1\nline2", "x" * 121):
        with pytest.raises(FactoryError) as caught:
            planning.add_idea(state, "text", title=bad)
        assert caught.value.code == "usage_error" and caught.value.exit_code == 2


def test_idea_edit(project, state, capsys):
    cli(capsys, "idea", "add", "Initial description")
    code, out = cli(capsys, "idea", "edit", "1", "--title", "  Short name  ")
    assert code == 0, out
    assert (out["data"]["title"], out["data"]["text"]) == ("Short name", "Initial description")
    code, out = cli(capsys, "idea", "edit", "I-1", "--text", "Updated\ndescription")
    assert code == 0, out
    assert (out["data"]["title"], out["data"]["text"]) == ("Short name", "Updated\ndescription")
    code, out = cli(capsys, "idea", "edit", "I-1", "--title", "")
    assert code == 0, out
    assert out["data"]["title"] is None and out["data"]["text"] == "Updated\ndescription"
    code, out = cli(capsys, "idea", "edit", "I-1")
    assert code == 2 and out["error"]["code"] == "usage_error"
    code, out = cli(capsys, "idea", "edit", "I-99", "--title", "x")
    assert code == 3 and out["error"]["code"] == "idea_not_found"


def test_old_ideas_without_title_keep_working(project, state, capsys):
    state.mkdir(parents=True, exist_ok=True)
    (state / "planning.json").write_text(json.dumps({
        "schema_version": 1, "next_idea": 2,
        "ideas": [{"id": "I-1", "text": "Legacy idea", "created_at": "2026-01-01T00:00:00Z",
                   "state": "open", "designing": None}],
        "groups": {}, "todo": [],
    }))
    code, out = cli(capsys, "idea", "list")
    assert code == 0 and out["data"]["ideas"][0]["text"] == "Legacy idea"
    assert planning.design_brief(out["data"]["ideas"][0]) == (
        "/factory-design Legacy idea (board idea I-1: reserve the change with --idea I-1)")
    code, out = cli(capsys, "idea", "edit", "I-1", "--title", "Now titled")
    assert code == 0 and out["data"]["title"] == "Now titled"


def test_idea_title_reaches_design_brief_and_retired_designer(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "Sync with Google Calendar and handle timezones", "--title", "Calendar sync")
    code, out = cli(capsys, "idea", "design", "1", "--agent", "claude")
    assert code == 0, out
    run = runs.read(state, out["data"]["run"])
    assert "Calendar sync" in run["prompt"]
    assert "Sync with Google Calendar and handle timezones" in run["prompt"]
    code, out = cli(capsys, "design", "register", "--slug", "cal-sync", "--idea", "I-1")
    assert code == 0, out
    change = out["data"]["change"]
    assert planning_file(state)["designers"][change]["title"] == "Calendar sync"


def test_antigravity_designer_receives_sandbox_note(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "Design with Antigravity")
    code, out = cli(capsys, "idea", "design", "1", "--agent", "antigravity")
    assert code == 0, out
    run = runs.read(state, out["data"]["run"])
    assert run is not None
    assert "BypassSandbox: true" in run["prompt"]
    assert run["prompt"].startswith("/factory-design")

