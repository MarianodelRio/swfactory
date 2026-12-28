from __future__ import annotations

from conftest import cli
from test_claim_launch import orca_calls

from swfactory.store import runs


def test_analyst_role_and_question_event(store):
    assert "analyst" in runs.ROLES
    assert "analyst" in runs.QUESTION_ROLES
    run = runs.create(store.root, {"kind": "improve", "id": "repo"}, "analyst", "claude",
                      "/factory-improve --all", "/tmp", "Analyze usage", None, None)
    runs.record_event(store.root, run["id"], "Stop", {
        "session_id": "sess-1",
        "last_assistant_message": "Found 3 patterns.\n\nShould I draft designs for all three?",
    })
    updated = runs.read(store.root, run["id"])
    assert updated is not None
    assert updated["agent_state"] == "asking"
    assert "Should I draft designs" in (updated.get("question") or "")


def test_improve_start_requires_scope_and_rejects_both(project, capsys):
    code, out = cli(capsys, "improve", "start", "--agent", "claude")
    assert code == 2 and out["error"]["code"] == "usage_error"

    code, out = cli(capsys, "improve", "start", "--since", "2026-12-01", "--all", "--agent", "claude")
    assert code == 2 and out["error"]["code"] == "usage_error"

    code, out = cli(capsys, "improve", "start", "--since", "not-a-date-or-commit", "--agent", "claude")
    assert code == 2 and out["error"]["code"] == "window_invalid"


def test_improve_start_launches_in_main_checkout_and_refuses_concurrent(project, store, fake_orca, capsys):
    code, out = cli(capsys, "improve", "start", "--since", "2026-12-01", "--agent", "claude")
    assert code == 0, out
    launch = orca_calls(fake_orca, "terminal create")[0]
    assert launch[launch.index("--worktree") + 1] == f"path:{project.root}"
    assert launch[launch.index("--title") + 1] == "Analyze usage"

    run = runs.read(store.root, out["data"]["run"])
    assert run is not None
    assert run["prompt"].splitlines()[0] == "/factory-improve --since 2026-12-01"
    assert "Write to the person in English" in run["prompt"]
    assert (run["provider"], run["role"], run["subject"], run["cwd"]) == (
        "claude", "analyst", {"kind": "improve", "id": "repo"}, str(project.root),
    )
    assert out["data"]["terminal"] == run["terminal"]["ref"]
    assert out["data"]["agent"] == "claude"
    assert out["data"]["scope"] == "2026-12-01"
    assert out["data"]["message"].startswith("analysis started")

    code, out2 = cli(capsys, "improve", "start", "--all", "--agent", "claude")
    assert code == 3 and out2["error"]["code"] == "improve_running"
    assert len(orca_calls(fake_orca, "terminal create")) == 1

    runs.update(store.root, run["id"], lambda r: r.update(status="finished", end_reason="stopped"))
    code, out3 = cli(capsys, "improve", "start", "--all", "--agent", "codex")
    assert code == 0, out3
    assert out3["data"]["run"] != run["id"]
    run3 = runs.read(store.root, out3["data"]["run"])
    assert run3 is not None
    assert run3["prompt"].splitlines()[0] == "/factory-improve --all"
    assert "Write to the person in English" in run3["prompt"]
    assert run3["provider"] == "codex"


def test_antigravity_analyst_receives_sandbox_note(project, store, fake_orca, capsys):
    code, out = cli(capsys, "improve", "start", "--all", "--agent", "antigravity")
    assert code == 0, out
    run = runs.read(store.root, out["data"]["run"])
    assert run is not None
    assert "BypassSandbox: true" in run["prompt"]
    assert run["prompt"].startswith("/factory-improve --all")
