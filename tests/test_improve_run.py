from __future__ import annotations

import pytest
from test_claim_launch import orca_calls

from swfactory.app.improve import run as improve_run
from swfactory.cli.spec import task_context
from swfactory.core.output import FactoryError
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


@pytest.mark.parametrize("since, all_sessions, code", [
    (None, False, "usage_error"),
    ("2026-12-01", True, "usage_error"),
    ("not-a-date-or-commit", False, "window_invalid"),
])
def test_improve_start_requires_scope_and_rejects_both(project, since, all_sessions, code):
    with pytest.raises(FactoryError) as caught:
        improve_run.start(since, all_sessions, "claude", task_context())
    assert caught.value.code == code and caught.value.exit_code == 2


def test_improve_start_launches_in_main_checkout_and_refuses_concurrent(project, store, fake_orca):
    data, _ = improve_run.start("2026-12-01", False, "claude", task_context())
    launch = orca_calls(fake_orca, "terminal create")[0]
    assert launch[launch.index("--worktree") + 1] == f"path:{project.root}"
    assert launch[launch.index("--title") + 1] == "Analyze usage"

    run = runs.read(store.root, data["run"])
    assert run is not None
    assert run["prompt"].splitlines()[0] == "/factory-improve --since 2026-12-01"
    assert "Write to the person in English" in run["prompt"]
    assert (run["provider"], run["role"], run["subject"], run["cwd"]) == (
        "claude", "analyst", {"kind": "improve", "id": "repo"}, str(project.root),
    )
    assert data["terminal"] == run["terminal"]["ref"]
    assert data["agent"] == "claude"
    assert data["scope"] == "2026-12-01"
    assert data["message"].startswith("analysis started")

    with pytest.raises(FactoryError) as caught:
        improve_run.start(None, True, "claude", task_context())
    assert caught.value.code == "improve_running" and caught.value.exit_code == 3
    assert len(orca_calls(fake_orca, "terminal create")) == 1

    runs.update(store.root, run["id"], lambda r: r.update(status="finished", end_reason="stopped"))
    again, _ = improve_run.start(None, True, "codex", task_context())
    assert again["run"] != run["id"]
    run3 = runs.read(store.root, again["run"])
    assert run3 is not None
    assert run3["prompt"].splitlines()[0] == "/factory-improve --all"
    assert "Write to the person in English" in run3["prompt"]
    assert run3["provider"] == "codex"


def test_antigravity_analyst_receives_sandbox_note(project, store, fake_orca):
    data, _ = improve_run.start(None, True, "antigravity", task_context())
    run = runs.read(store.root, data["run"])
    assert run is not None
    assert "BypassSandbox: true" in run["prompt"]
    assert run["prompt"].startswith("/factory-improve --all")
