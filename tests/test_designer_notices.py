"""Tests for false designer notices, subagent running detection, and closing idle designers on approval."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import DESIGN, cli
from launcher_support import set_liveness
from test_board import (  # noqa: F401
    awaiting_designer,
    change_row,
    collect,
    design_with_designer,
    get,
    home,
    live,
    post,
    reply_run,
    run_page,
    working,
)

from swfactory.app import design, planning, run_control, spawn, task_context
from swfactory.store import runs
from swfactory.store.state import TaskStore


def _make_unapproved_change(repo, change_id: str = "CHG-0013") -> None:
    folder = repo.root / ".factory" / "changes" / f"{change_id}-room-capacity"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "design.md").write_text(DESIGN.replace("CHG-0012", change_id), encoding="utf-8")


def test_working_designer_suppresses_design_ready_and_disables_approve(working, home, capsys):  # noqa: F811
    state, run = design_with_designer(working, capsys)
    set_liveness(state, run, "alive")
    runs.record_event(state, run, "PreToolUse", {"tool_name": "Write"})
    change_id = cli(capsys, "design", "register", "--slug", "room-capacity", "--idea", "I-1")[1]["data"]["change"]
    folder = working.root / ".factory" / "changes" / f"{change_id}-room-capacity"
    (folder / "design.md").write_text(DESIGN.replace("CHG-0012", change_id), encoding="utf-8")

    data = collect(working, home)
    chg = next(c for c in data["changes"] if c["id"] == change_id)
    assert chg["phase"] == "awaiting_approval"
    assert chg["card"]["button"] is None and not chg["card"]["notify"]
    assert chg["why"]["code"] == "designing"
    assert chg["why"]["who"] == "agent"

    # Once idle with no open subagent, design_ready returns
    runs.record_event(state, run, "Stop", {"last_assistant_message": "Design ready."})
    data = collect(working, home)
    chg = next(c for c in data["changes"] if c["id"] == change_id)
    assert chg["card"]["button"] == "approve" and chg["card"]["notify"]
    assert chg["why"]["code"] == "awaiting_approval"
    assert chg["why"]["who"] == "person"


def test_reapproval_with_working_designer_shows_revising_and_no_attention(working, home):  # noqa: F811
    state = working.root / ".factory" / "state"
    design_file = working.root / ".factory" / "changes" / "CHG-0012" / "design.md"
    design_file.write_text(design_file.read_text(encoding="utf-8") + "\nEdited in chat.\n", encoding="utf-8")
    run = reply_run(state, "designer", "working", {"kind": "change", "id": "CHG-0012"})
    set_liveness(state, run, "alive")

    chg = next(c for c in collect(working, home)["changes"] if c["id"] == "CHG-0012")
    assert chg["phase"] == "awaiting_approval"
    assert chg["reapproval"] is True
    assert chg["card"]["button"] is None and not chg["card"]["notify"]
    assert chg["why"]["code"] == "design_revising"
    assert chg["why"]["who"] == "agent"


def test_idle_designer_with_open_subagent_is_busy_not_idle_or_ready(working, home, capsys):  # noqa: F811
    state, run = design_with_designer(working, capsys)
    set_liveness(state, run, "alive")
    runs.record_event(state, run, "SubagentStart", {"agent_id": "sub-1", "agent_type": "Explore"})
    runs.record_event(state, run, "Stop", {"last_assistant_message": "Waiting for research."})

    # Still an idea: no attention, why is designing
    data = collect(working, home)
    [idea] = data["ideas"]
    assert idea["card"]["state"] == "Designing"
    assert idea["why"]["code"] == "designing"

    # Registered change in_design: no attention, why is designing
    change_id = cli(capsys, "design", "register", "--slug", "room-capacity", "--idea", "I-1")[1]["data"]["change"]
    data = collect(working, home)
    chg = next(c for c in data["changes"] if c["id"] == change_id)
    assert chg["phase"] == "in_design"
    assert chg["card"]["button"] is None and not chg["card"]["notify"]
    assert chg["why"]["code"] == "designing"

    # Valid design written while subagent still open: still designing, no design_ready
    folder = working.root / ".factory" / "changes" / f"{change_id}-room-capacity"
    (folder / "design.md").write_text(DESIGN.replace("CHG-0012", change_id), encoding="utf-8")
    data = collect(working, home)
    chg = next(c for c in data["changes"] if c["id"] == change_id)
    assert chg["phase"] == "awaiting_approval"
    assert chg["card"]["button"] is None and not chg["card"]["notify"]
    assert chg["why"]["code"] == "designing"
    assert chg["agent"]["subagent_running"] is True

    # Subagent finishes and the designer finishes its turn: now design_ready
    runs.record_event(state, run, "SubagentStop", {"agent_id": "sub-1", "agent_type": "Explore"})
    runs.record_event(state, run, "Stop", {"last_assistant_message": "Design is ready."})
    data = collect(working, home)
    chg = next(c for c in data["changes"] if c["id"] == change_id)
    assert chg["card"]["button"] == "approve" and chg["card"]["notify"]
    assert chg["why"]["code"] == "awaiting_approval"
    assert chg["agent"]["subagent_running"] is False


def test_post_approval_designer_asking_raises_neither_attention_nor_why(working, home):  # noqa: F811
    state = working.root / ".factory" / "state"
    run = reply_run(state, "designer", "asking", {"kind": "change", "id": "CHG-0012"},
                    question="Start CHG-0012-01?")
    set_liveness(state, run, "alive")

    chg = next(c for c in collect(working, home)["changes"] if c["id"] == "CHG-0012")
    assert chg["phase"] == "in_development"
    assert chg["card"]["button"] is None and not chg["card"]["notify"]
    assert chg["why"]["code"] == "tasks_moving"

    # Waiting for permission still raises attention and why
    runs.update(state, run, lambda r: r.update(agent_state="waiting", notification="Allow bash?"))
    chg = next(c for c in collect(working, home)["changes"] if c["id"] == "CHG-0012")
    assert chg["card"]["state"] == "Stopped"
    assert chg["why"]["code"] == "designer_permission"


@pytest.mark.integration
def test_board_js_disables_approve_and_hides_ready_while_designer_busy(tmp_path):
    run_page(tmp_path, """(() => {
Element.prototype.cloneNode = function () { return new Element(this.tag); };
data = { providers: { installed: ["claude"], configured: {} }, changes: [], tasks: [] };
const mkWhy = (code, text, who = "agent") => ({
  code, text, msg: { key: text }, who, next: "", next_msg: { key: "" },
});
const busyWorking = {
  id: "CHG-0012",
  title: "Feat",
  phase: "awaiting_approval",
  revising: false,
  reapproval: false,
  tasks: [],
  agent: { run: "r1", role: "designer", provider: "claude", state: "working", active: true, subagent_running: false },
  why: mkWhy("designing", "The design is being written.", "agent"),
  card: mkCard("Designing"),
};
const busySubagent = {
  ...busyWorking,
  agent: { run: "r1", role: "designer", provider: "claude", state: "idle", active: true, subagent_running: true },
};
for (const chg of [busyWorking, busySubagent]) {
  const btn = approveControl(chg, "Approve", "Confirm");
  if (!("disabled" in btn.attrs) || btn.attrs.disabled === null || btn.attrs.disabled === false) {
    throw new Error("approveControl must be disabled while designer is busy: " + JSON.stringify(btn.attrs));
  }
  const row = featureRow(chg);
  if (row.textContent.includes("Designer needs you") || row.textContent.includes("Awaiting approval")) {
    throw new Error("featureRow showed ready/needs-you while designer busy: " + row.textContent);
  }
  const sum = designSummary(chg, { goal: "G", tasks: [], criteria: [] }, false);
  if (sum.textContent.includes("Awaiting your approval") || !sum.textContent.includes("Designing")) {
    throw new Error("designSummary wrong while designer busy: " + sum.textContent);
  }
}
})();""", token="tok")


def test_board_approval_closes_idle_designer_and_clears_revising(live, project, monkeypatch):  # noqa: F811
    url, token, state, run = awaiting_designer(live, project)
    # Set stale revising mark in planning.json
    planning._update(state, lambda d: d["designers"]["CHG-0012"].__setitem__(
        "revising", {"run": run, "at": "2026-12-20T09:00:00Z"}
    ))
    runs.update(state, run, lambda r: r.update(last_event_at="2026-12-20T10:00:00Z"))
    stopped: list[str] = []
    closed: list[str] = []
    monkeypatch.setattr(run_control, "stop", lambda _root, run_id: stopped.append(run_id) or True)
    monkeypatch.setattr(spawn, "close", lambda r, *_a: closed.append(r["id"]) or True)

    status, answer = post(url + "api/changes/approve", {"change": "CHG-0012"}, token)
    assert status == 200, answer
    assert stopped == [run]
    assert closed == [run]
    assert "revising" not in planning.read(state)["designers"]["CHG-0012"]


def test_cli_approval_closes_idle_designer_unless_run_inside_designer(live, project, capsys, monkeypatch):  # noqa: F811
    _, _, state, run = awaiting_designer(live, project)
    stopped: list[str] = []
    closed: list[str] = []
    monkeypatch.setattr(run_control, "stop", lambda _root, run_id: stopped.append(run_id) or True)
    monkeypatch.setattr(spawn, "close", lambda r, *_a: closed.append(r["id"]) or True)

    # Inside the designer itself: deferred, never stopped mid-turn
    monkeypatch.setenv(runs.RUN_VARIABLE, run)
    code, out = cli(capsys, "design", "approve", "CHG-0012", "--message", "approve CHG-0012")
    assert code == 0, out
    assert stopped == [] and closed == []

    # Edit design and approve from outside CLI while designer is idle: closed at once
    monkeypatch.delenv(runs.RUN_VARIABLE)
    design_file = project.root / ".factory" / "changes" / "CHG-0012" / "design.md"
    design_file.write_text(design_file.read_text(encoding="utf-8") + "\nSecond edit.\n", encoding="utf-8")
    code, out = cli(capsys, "design", "approve", "CHG-0012", "--message", "approve CHG-0012")
    assert code == 0, out
    assert stopped == [run]
    assert closed == [run]


def test_board_approval_does_not_stop_working_or_asking_designer(live, project, monkeypatch):  # noqa: F811
    url, token, state, run = awaiting_designer(live, project)
    runs.update(state, run, lambda r: r.update(agent_state="asking", question="Approve?"))
    stopped: list[str] = []
    monkeypatch.setattr(run_control, "stop", lambda _root, run_id: stopped.append(run_id) or True)
    status, answer = post(url + "api/changes/approve", {"change": "CHG-0012"}, token)
    assert status == 200, answer
    assert stopped == []


def test_deferred_close_after_grace_only_when_idle_and_current(project, monkeypatch):  # noqa: F811
    state = project.root / ".factory" / "state"
    folder = project.root / ".factory" / "changes" / "CHG-0012"
    ctx = task_context.Context(project.root, TaskStore(state))

    run = reply_run(state, "designer", "working", {"kind": "idea", "id": "I-1"})
    set_liveness(state, run, "alive")
    planning._update(state, lambda d: d.__setitem__("designers", {"CHG-0012": {"idea": "I-1", "run": run}}))

    # Approve inside the designer
    monkeypatch.setenv(runs.RUN_VARIABLE, run)
    design_file = folder / "design.md"
    design_file.write_text(design_file.read_text(encoding="utf-8") + "\nNew.\n", encoding="utf-8")
    design.approve("CHG-0012", folder.parent, "approve CHG-0012", "chat", project.root, ctx.store)
    monkeypatch.delenv(runs.RUN_VARIABLE)

    stopped: list[str] = []
    closed: list[str] = []
    monkeypatch.setattr(run_control, "stop", lambda _root, run_id: stopped.append(run_id) or True)
    monkeypatch.setattr(spawn, "close", lambda r, *_a: closed.append(r["id"]) or True)

    approval = json.loads((folder / "approval.json").read_text(encoding="utf-8"))
    approved_dt = datetime.strptime(approval["approved_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    runs.update(state, run, lambda r: r.update(
        agent_state="idle",
        last_event_at=(approved_dt + timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    ))

    # Within grace: not closed
    too_soon = (approved_dt + timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    planning.close_approved_designers(ctx, at=too_soon)
    assert stopped == []

    # After grace, if asking or open subagent: not closed
    after_grace = (approved_dt + timedelta(seconds=planning.APPROVAL_CLOSE_GRACE + 30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs.update(state, run, lambda r: r.update(agent_state="asking"))
    planning.close_approved_designers(ctx, at=after_grace)
    assert stopped == []

    runs.update(state, run, lambda r: r.update(
        agent_state="idle",
        subagents=[{"id": "s1", "type": "Explore", "started": after_grace, "ended": None, "last": None}],
    ))
    planning.close_approved_designers(ctx, at=after_grace)
    assert stopped == []

    # Idle with no open subagent after grace: closed
    runs.update(state, run, lambda r: r.update(subagents=[]))
    planning.close_approved_designers(ctx, at=after_grace)
    assert stopped == [run]
    assert closed == [run]


def test_redesign_resumes_designer_closed_on_approval(project, monkeypatch):  # noqa: F811
    state = project.root / ".factory" / "state"
    ctx = task_context.Context(project.root, TaskStore(state))
    run = reply_run(state, "designer", "idle", {"kind": "idea", "id": "I-1"}, session="sess-closed")
    runs.update(state, run, lambda r: r.update(status="finished", end_reason="stopped"))
    planning._update(state, lambda d: d.__setitem__("designers", {"CHG-0012": {"idea": "I-1", "run": run}}))

    resumed: list[tuple[str, str]] = []

    def fake_start(root, subject, role, provider, prompt, cwd, title, model, effort, opener, **kw):
        rec = runs.create(root, subject, role, provider, prompt, cwd, title)
        resumed.append((kw.get("resume_session"), prompt))
        return rec

    monkeypatch.setattr(spawn, "start", fake_start)
    monkeypatch.setattr(task_context, "opener", lambda _ctx, _prefer=None: None)

    data, _ = planning.request_redesign("CHG-0012", "CHG-0012-01", "Add field", ctx)
    assert data["mode"] == "new_run"
    assert resumed and resumed[0][0] == "sess-closed"
    assert "Add field" in resumed[0][1]


def test_revising_designer_can_approve_from_its_own_run_only(live, project, capsys, monkeypatch):  # noqa: F811
    url, token, state, run = awaiting_designer(live, project)
    planning._mark_revising(state, "CHG-0012", run)
    runs.update(state, run, lambda r: r.update(agent_state="working", last_event="userpromptsubmit"))

    # No run: refused
    monkeypatch.delenv(runs.RUN_VARIABLE, raising=False)
    code, out = cli(capsys, "design", "approve", "CHG-0012", "--message", "approve CHG-0012")
    assert code == 3 and out["error"]["code"] == "design_revising"

    # Another run: refused
    monkeypatch.setenv(runs.RUN_VARIABLE, "other-run")
    code, out = cli(capsys, "design", "approve", "CHG-0012", "--message", "approve CHG-0012")
    assert code == 3 and out["error"]["code"] == "design_revising"

    # Marked revising run, but with an open subagent: refused
    monkeypatch.setenv(runs.RUN_VARIABLE, run)
    runs.record_event(state, run, "SubagentStart", {"agent_id": "sub-1", "agent_type": "Explore"})
    code, out = cli(capsys, "design", "approve", "CHG-0012", "--message", "approve CHG-0012")
    assert code == 3 and out["error"]["code"] == "design_revising"

    # Board is still refused even when SWFACTORY_RUN is the marked revising run
    runs.record_event(state, run, "SubagentStop", {"agent_id": "sub-1", "agent_type": "Explore"})
    status, answer = post(url + "api/changes/approve", {"change": "CHG-0012"}, token)
    assert (status, answer["error"]["code"]) == (409, "design_revising")

    # Marked revising run with no open subagent: allowed
    code, out = cli(capsys, "design", "approve", "CHG-0012", "--message", "approve CHG-0012")
    assert code == 0, out
