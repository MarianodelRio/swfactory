"""Tests for Slice B: team actions, messaging policy, guarded replies, and task notes."""

from __future__ import annotations

import contextlib
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from swfactory.adapters import terminals
from swfactory.app import task_context
from swfactory.app.agents import replies, run_control, team_messages
from swfactory.app.task import catalog
from swfactory.app.task_context import Context
from swfactory.board import audit as board_audit
from swfactory.board.actions import spec
from swfactory.board.actions import team as team_actions
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError
from swfactory.domain.records import RunRole, RunSubject
from swfactory.store import runs
from swfactory.store.state import TaskStore

pytestmark = pytest.mark.allow_unknown_record_keys


def _make_ctx(tmp_path: Path) -> Context:
    state_dir = tmp_path / ".factory" / "state"
    return Context(tmp_path, TaskStore(state_dir, {"via": "board"}))


def _make_task(ctx: Context, task_id: str = "CHG-0012-01", state: str = "in_progress",
               run_id: str | None = None, attempt_id: int = 1,
               review_runs: list[dict[str, Any]] | None = None) -> None:
    def apply(current: Any) -> Any:
        current["state"] = state
        current["attempts"] = [{
            "id": attempt_id, "agent": "codex", "started_at": "2027-01-02T18:00:00Z",
            "run": run_id,
        }]
        if review_runs is not None:
            current["review_runs"] = review_runs
        return current
    ctx.store.update_task(task_id, apply, "test")


def _make_run(root: Path, subject: RunSubject, role: RunRole = "lead", **updates: Any) -> runs.Run:
    run = runs.create(root, subject, role, "codex", "prompt", str(root.parent), "Update import preview",
                      attempt=updates.pop("attempt", 1))
    if updates:
        run = runs.update(root, run["id"], lambda r: r.update(updates))
    return run


def _set_alive(root: Path, run_id: str, port: int = 1, pid: int = 99999) -> runs.Run:
    return runs.update(root, run_id, lambda r: r.update(
        status="running",
        wrapper={"pid": pid, "start": "0"},
        control={"port": port, "token": "secret-token"},
    ))


# --- 1. Event revision and board stamp -----------------------------------------------------------


def test_event_rev_increments_atomically_and_changes_stamp_within_same_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_dir = tmp_path / ".factory" / "state"
    run = _make_run(state_dir, {"kind": "task", "id": "CHG-0012-01"})
    assert runs.event_rev(run) == 0

    monkeypatch.setattr(runs, "now", lambda: "2027-01-02T18:55:00Z")
    runs.record_event(state_dir, run["id"], "Stop", {"session_id": "s-1", "last_assistant_message": "Done?"})
    first = runs.read(state_dir, run["id"])
    assert first is not None and runs.event_rev(first) == 1
    stamp1 = run_control.run_stamp(first)
    assert stamp1.startswith("v1:")

    # Second event in the exact same second: last_event_at is identical, but event_rev advances.
    runs.record_event(state_dir, run["id"], "Stop", {"session_id": "s-1", "last_assistant_message": "Really?"})
    second = runs.read(state_dir, run["id"])
    assert second is not None and runs.event_rev(second) == 2
    assert second["last_event_at"] == first["last_event_at"]
    stamp2 = run_control.run_stamp(second)
    assert stamp2 != stamp1

    assert run_control.reply_refusal(second, stamp1, alive=True) == "reply_stale"
    assert run_control.reply_refusal(second, stamp2, alive=True) is None
    # Legacy CLI timestamp form is preserved.
    assert run_control.reply_refusal(second, "2027-01-02T18:55:00Z", alive=True) is None
    assert run_control.reply_refusal(second, "2027-01-02T18:54:00Z", alive=True) == "reply_stale"


# --- 2. Capability policy: roles, waiting_review, quiet Stop, successors -------------------------


def test_capability_lead_and_designer_and_exclusions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _make_ctx(tmp_path)
    root = ctx.store.root
    monkeypatch.setattr(runs, "wrapper_alive", lambda r: r.get("status") == "running")

    # Working lead -> note
    lead = _make_run(root, {"kind": "task", "id": "CHG-0012-01"}, role="lead",
                     agent_state="working", session_id="s-1", last_event_at="2027-01-02T18:55:00Z")
    lead = _set_alive(root, lead["id"])
    _make_task(ctx, "CHG-0012-01", state="in_progress", run_id=lead["id"])
    task_rec = ctx.store.read_task("CHG-0012-01")
    idx = runs.by_subject(root)
    mode, expect = team_messages.capability(ctx, lead, idx, task_rec)
    assert mode == "note" and expect == run_control.run_stamp(lead)

    # Asking lead -> reply
    lead = runs.update(root, lead["id"], lambda r: r.update(agent_state="asking"))
    idx = runs.by_subject(root)
    mode, expect = team_messages.capability(ctx, lead, idx, task_rec)
    assert mode == "reply" and expect == run_control.run_stamp(lead)

    # Waiting-review lead -> (None, None)
    _make_task(ctx, "CHG-0012-01", state="in_review", run_id=lead["id"],
               review_runs=[{"attempt": 1, "status": "running"}])
    task_rec_review = ctx.store.read_task("CHG-0012-01")
    assert team_messages.capability(ctx, lead, idx, task_rec_review) == (None, None)

    # Quietly exited lead with recorded Stop evidence -> reply
    _make_task(ctx, "CHG-0012-01", state="in_progress", run_id=lead["id"])
    task_rec = ctx.store.read_task("CHG-0012-01")
    lead = runs.update(root, lead["id"], lambda r: r.update(
        status="finished", end_reason="exited", exit_code=0, agent_state="ended", last_event="Stop",
    ))
    idx = runs.by_subject(root)
    mode, expect = team_messages.capability(ctx, lead, idx, task_rec)
    assert mode == "reply" and expect == run_control.run_stamp(lead)

    # Superseded lead (newer same-session successor exists) -> old is (None, None), successor is reply
    succ = _make_run(root, {"kind": "task", "id": "CHG-0012-01"}, role="lead",
                     agent_state="idle", session_id="s-1", resume_session="s-1",
                     last_event_at="2027-01-02T18:56:00Z")
    succ = _set_alive(root, succ["id"])
    idx = runs.by_subject(root)
    assert team_messages.capability(ctx, lead, idx, task_rec) == (None, None)
    mode, expect = team_messages.capability(ctx, succ, idx, task_rec)
    assert mode == "reply" and expect == run_control.run_stamp(succ)

    # Stopped / failed / limited -> (None, None)
    stopped = runs.update(root, succ["id"], lambda r: r.update(
        status="finished", end_reason="stopped", agent_state="ended",
    ))
    idx = runs.by_subject(root)
    assert team_messages.capability(ctx, stopped, idx, task_rec) == (None, None)

    # Reviewer -> (None, None)
    rev = _make_run(root, {"kind": "task", "id": "CHG-0012-01"}, role="reviewer",
                    agent_state="idle", session_id="s-r")
    rev = _set_alive(root, rev["id"])
    idx = runs.by_subject(root)
    assert team_messages.capability(ctx, rev, idx, task_rec) == (None, None)

    # Designer: newest recorded for its subject
    d1 = _make_run(root, {"kind": "idea", "id": "IDEA-1"}, role="designer",
                   agent_state="idle", session_id="s-d1")
    d2 = _make_run(root, {"kind": "idea", "id": "IDEA-1"}, role="designer",
                   agent_state="asking", session_id="s-d1", resume_session="s-d1")
    d2 = _set_alive(root, d2["id"])
    idx = runs.by_subject(root)
    assert team_messages.capability(ctx, d1, idx, None) == (None, None)
    mode, expect = team_messages.capability(ctx, d2, idx, None)
    assert mode == "reply" and expect == run_control.run_stamp(d2)


# --- 3. Board actions validation, DTOs, and safe errors -----------------------------------------


def test_reply_and_note_validation_and_safe_errors(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    secret_text = "token=ghp_1234567890abcdef hello"

    # Invalid run id -> usage_error
    with pytest.raises(FactoryError) as exc_info:
        team_actions.REPLY.handler(spec.Params(team_actions.REPLY.fields, {
            "run": "../bad", "expect": "v1:abc", "text": "hi",
        }), ctx)
    assert exc_info.value.code == "usage_error"

    # Text over 4000 chars before trimming -> usage_error
    with pytest.raises(FactoryError) as exc_info:
        team_actions.REPLY.handler(spec.Params(team_actions.REPLY.fields, {
            "run": "R-1", "expect": "v1:abc", "text": ("a" * 4000) + " ",
        }), ctx)
    assert exc_info.value.code == "usage_error"

    # Control characters -> usage_error without echoing text
    with pytest.raises(FactoryError) as exc_info:
        team_actions.NOTE.handler(spec.Params(team_actions.NOTE.fields, {
            "run": "R-1", "expect": "v1:abc", "text": f"{secret_text}\x07",
        }), ctx)
    assert exc_info.value.code == "usage_error"
    assert "ghp_" not in exc_info.value.message and "hello" not in exc_info.value.message

    # Unknown run -> run_not_found
    with pytest.raises(FactoryError) as exc_info:
        team_actions.REPLY.handler(spec.Params(team_actions.REPLY.fields, {
            "run": "R-999", "expect": "v1:abc", "text": "hi",
        }), ctx)
    assert exc_info.value.code == "run_not_found"


def test_reply_success_and_replacement_and_manual_dto(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _make_ctx(tmp_path)
    root = ctx.store.root
    monkeypatch.setattr(runs, "wrapper_alive", lambda r: r.get("status") == "running")

    lead = _make_run(root, {"kind": "task", "id": "CHG-0012-01"}, role="lead",
                     agent_state="asking", session_id="s-1", last_event_at="2027-01-02T18:55:00Z",
                     terminal={"opener": "manual", "ref": None})
    lead = _set_alive(root, lead["id"])
    _make_task(ctx, "CHG-0012-01", state="in_progress", run_id=lead["id"])
    stamp = run_control.run_stamp(lead)

    # Live path: session_resumed
    monkeypatch.setattr(run_control, "control", lambda *a, **k: {"ok": True, "run": lead})
    data, warnings = team_actions.REPLY.handler(spec.Params(team_actions.REPLY.fields, {
        "run": lead["id"], "expect": stamp, "text": "Include invalid rows.", "extra_ignored": 123,
    }), ctx)
    assert warnings == []
    assert data == {"run": lead["id"], "receipt": "session_resumed", "new_run": None, "command": None}

    # Finished quiet Stop path with manual opener -> run_manually + masked command
    lead = runs.update(root, lead["id"], lambda r: r.update(
        status="finished", end_reason="exited", exit_code=0, agent_state="ended", last_event="Stop",
    ))
    stamp2 = run_control.run_stamp(lead)
    monkeypatch.setattr(task_context, "opener", lambda _ctx, prefer=None: terminals.Manual())
    data, _ = team_actions.REPLY.handler(spec.Params(team_actions.REPLY.fields, {
        "run": lead["id"], "expect": stamp2, "text": "Include token=ghp_1234567890abcdef",
    }), ctx)
    assert set(data.keys()) == {"run", "receipt", "new_run", "command"}
    assert data["run"] == lead["id"]
    assert data["receipt"] == "run_manually"
    assert isinstance(data["new_run"], str) and data["new_run"] != lead["id"]
    assert isinstance(data["command"], str) and data["new_run"] in data["command"]
    assert "ghp_" not in data["command"]


def test_note_action_writes_masked_note_and_checks_guard_under_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx(tmp_path)
    root = ctx.store.root
    monkeypatch.setattr(runs, "wrapper_alive", lambda r: r.get("status") == "running")

    lead = _make_run(root, {"kind": "task", "id": "CHG-0012-01"}, role="lead",
                     agent_state="working", session_id="s-1")
    lead = _set_alive(root, lead["id"])
    _make_task(ctx, "CHG-0012-01", state="in_progress", run_id=lead["id"])
    monkeypatch.setattr(catalog, "find_task", lambda tid, _c: {"id": tid, "change": "CHG-0012"})
    stamp = run_control.run_stamp(lead)

    # Stale stamp -> reply_stale, no note written
    with pytest.raises(FactoryError) as exc_info:
        team_actions.NOTE.handler(spec.Params(team_actions.NOTE.fields, {
            "run": lead["id"], "expect": "v1:00000000", "text": "Check imports.",
        }), ctx)
    assert exc_info.value.code == "reply_stale"
    assert ctx.store.read_task("CHG-0012-01")["notes"] == []

    # Valid note -> queued_for_checkpoint, DTO has only 4 keys, store has via=board & read=False
    data, warnings = team_actions.NOTE.handler(spec.Params(team_actions.NOTE.fields, {
        "run": lead["id"], "expect": stamp, "text": "Check token=ghp_1234567890abcdef",
    }), ctx)
    assert warnings == []
    assert data == {"run": lead["id"], "receipt": "queued_for_checkpoint", "new_run": None, "command": None}
    saved = ctx.store.read_task("CHG-0012-01")
    assert len(saved["notes"]) == 1
    assert saved["notes"][0]["read"] is False
    assert saved["notes"][0]["pause"] is False
    assert "ghp_" not in saved["notes"][0]["text"]
    # CLI catalog.note contract stays unchanged
    cli_data, _ = catalog.note("CHG-0012-01", "CLI note", False, ctx)
    assert cli_data == {"task": "CHG-0012-01", "note": "CLI note", "pause": False}


# --- 4. Conservative error handling: lost ACK vs definite non-dispatch -------------------------


def test_lost_ack_returns_could_not_confirm_without_replacement_even_if_launcher_dies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx(tmp_path)
    root = ctx.store.root
    lead = _make_run(root, {"kind": "task", "id": "CHG-0012-01"}, role="lead",
                     agent_state="asking", session_id="s-1")

    # Bind a real TCP socket that accepts the request and immediately closes without sending an ACK.
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def accept_and_drop() -> None:
        conn, _ = srv.accept()
        with contextlib.suppress(OSError):
            conn.recv(4096)
            # Simulate launcher dying right after receiving the request bytes
            runs.update(root, lead["id"], lambda r: r.update(status="finished", end_reason="exited",
                                                             agent_state="ended", last_event="Stop"))
            conn.close()

    t = threading.Thread(target=accept_and_drop, daemon=True)
    t.start()
    try:
        lead = _set_alive(root, lead["id"], port=port)
        _make_task(ctx, "CHG-0012-01", state="in_progress", run_id=lead["id"])
        monkeypatch.setattr(runs, "wrapper_alive", lambda r: r.get("status") == "running")
        stamp = run_control.run_stamp(lead)

        spawn_called = False
        def fail_if_called(*_a: Any, **_k: Any) -> Any:
            nonlocal spawn_called
            spawn_called = True
            raise AssertionError("replacement must not run after possible dispatch")

        monkeypatch.setattr(replies, "resume_in_new_run", fail_if_called)

        with pytest.raises(FactoryError) as exc_info:
            team_actions.REPLY.handler(spec.Params(team_actions.REPLY.fields, {
                "run": lead["id"], "expect": stamp, "text": "Use option B.",
            }), ctx)
        assert exc_info.value.code == "could_not_confirm"
        assert exc_info.value.exit_code == EXIT_UNAVAILABLE
        assert not spawn_called
    finally:
        t.join(timeout=5)
        srv.close()


def test_definite_non_dispatch_with_verified_death_takes_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx(tmp_path)
    root = ctx.store.root

    # Unused port -> connect fails before any bytes are sent (definite non-dispatch).
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    unused_port = probe.getsockname()[1]
    probe.close()

    lead = _make_run(root, {"kind": "task", "id": "CHG-0012-01"}, role="lead",
                     agent_state="asking", session_id="s-1", last_event="Stop",
                     terminal={"opener": "manual", "ref": None})
    lead = _set_alive(root, lead["id"], port=unused_port)
    _make_task(ctx, "CHG-0012-01", state="in_progress", run_id=lead["id"])
    stamp = run_control.run_stamp(lead)

    calls = 0
    def fake_wrapper_alive(_r: runs.Run) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            # First check: alive, then it dies before connect
            runs.update(root, lead["id"], lambda r: r.update(status="finished", end_reason="exited",
                                                             agent_state="ended", last_event="Stop"))
            return True
        return False

    monkeypatch.setattr(runs, "wrapper_alive", fake_wrapper_alive)
    monkeypatch.setattr(task_context, "opener", lambda _ctx, prefer=None: terminals.Manual())

    data, _ = team_actions.REPLY.handler(spec.Params(team_actions.REPLY.fields, {
        "run": lead["id"], "expect": stamp, "text": "Use option B.",
    }), ctx)
    assert data["receipt"] == "run_manually"
    assert data["new_run"] is not None


def test_uncertain_opener_returns_could_not_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx(tmp_path)
    root = ctx.store.root
    lead = _make_run(root, {"kind": "task", "id": "CHG-0012-01"}, role="lead",
                     status="finished", end_reason="exited", exit_code=0, agent_state="ended",
                     last_event="Stop", session_id="s-1")
    _make_task(ctx, "CHG-0012-01", state="in_progress", run_id=lead["id"])
    stamp = run_control.run_stamp(lead)

    def uncertain_start(*_a: Any, **_k: Any) -> Any:
        err = FactoryError("launch_unconfirmed", "orca timed out", EXIT_UNAVAILABLE)
        err.unconfirmed = True
        raise err

    monkeypatch.setattr(task_context, "opener", lambda _ctx, prefer=None: terminals.Manual())
    monkeypatch.setattr(replies.spawn, "start", uncertain_start)

    with pytest.raises(FactoryError) as exc_info:
        team_actions.REPLY.handler(spec.Params(team_actions.REPLY.fields, {
            "run": lead["id"], "expect": stamp, "text": "Go ahead.",
        }), ctx)
    assert exc_info.value.code == "could_not_confirm"
    assert exc_info.value.exit_code == EXIT_UNAVAILABLE


def test_concurrent_board_replies_for_same_subject_are_serialized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx(tmp_path)
    root = ctx.store.root
    lead = _make_run(root, {"kind": "task", "id": "CHG-0012-01"}, role="lead",
                     agent_state="asking", session_id="s-1")
    lead = _set_alive(root, lead["id"])
    _make_task(ctx, "CHG-0012-01", state="in_progress", run_id=lead["id"])
    monkeypatch.setattr(runs, "wrapper_alive", lambda r: r.get("status") == "running")
    stamp = run_control.run_stamp(lead)

    def fake_control(*_a: Any, **_k: Any) -> dict[str, Any]:
        updated = runs.update(root, lead["id"], lambda r: r.update(
            restarts=int(r.get("restarts") or 0) + 1, agent_state="starting",
        ))
        return {"ok": True, "run": updated}

    monkeypatch.setattr(run_control, "control", fake_control)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def worker(msg: str) -> None:
        barrier.wait()
        try:
            team_actions.REPLY.handler(spec.Params(team_actions.REPLY.fields, {
                "run": lead["id"], "expect": stamp, "text": msg,
            }), ctx)
            outcomes.append("ok")
        except FactoryError as exc:
            outcomes.append(exc.code)

    threads = [threading.Thread(target=worker, args=(f"reply {i}",)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sorted(outcomes) == ["ok", "reply_stale"]


def test_audit_log_never_emits_message_text_or_expect(tmp_path: Path) -> None:
    log_path = tmp_path / "board.log"
    body = {
        "run": "R-101",
        "expect": "v1:deadbeef",
        "text": "secret-message-body token=ghp_1234567890abcdef",
    }
    board_audit.log_action(log_path, "/api/team/reply", body, 200, None)
    logged = log_path.read_text(encoding="utf-8")
    assert "/api/team/reply" in logged
    assert "run=R-101" in logged
    assert "secret-message-body" not in logged
    assert "v1:deadbeef" not in logged
    assert "ghp_" not in logged
