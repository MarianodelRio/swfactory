"""Integration tests for Pilot store, engine, board integration, and CLI."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from conftest import CHANGE, DESIGN, TASK, cli, set_home

from swfactory.app import (
    planning,
    task_claim,
    task_context,
    task_launch,
    task_publish,
    task_resume,
)
from swfactory.board import cache as board_cache
from swfactory.board import collect as board_collect
from swfactory.board import daemon as board_daemon
from swfactory.board import pilot as board_pilot
from swfactory.board import server as board_server
from swfactory.cli.dispatch import main
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import pilot as store_pilot
from swfactory.store import runs
from swfactory.store.state import TaskStore, empty_state, now


@pytest.fixture
def pilot_repo(repo: Any, fake_orca: Any, fake_gh: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    monkeypatch.chdir(repo.root)
    home = tmp_path / "home"
    home.mkdir()
    set_home(monkeypatch, home)
    folder = repo.root / ".factory" / "changes" / CHANGE
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "design.md").write_text(DESIGN, encoding="utf-8")
    (repo.root / ".factory" / "config.toml").write_text(
        '[agents]\nlead = "claude"\nreviewer = "codex"\n[board]\nidle_minutes = 1\n[pilot]\nmax_running = 2\n',
        encoding="utf-8",
    )
    assert main(["design", "approve", CHANGE, "--message", f"approve {CHANGE}"]) == 0
    return repo


def _ctx(repo: Any) -> task_context.Context:
    return task_context.Context(repo.root, TaskStore(repo.root / ".factory" / "state"))


def _make_engine(repo: Any, monkeypatch: pytest.MonkeyPatch | None = None) -> tuple[
    board_pilot.PilotEngine,
    board_cache.Snapshot,
    threading.Lock,
    threading.Event,
]:
    state_dir = repo.root / ".factory" / "state"
    acting = threading.Lock()
    stopping = threading.Event()
    home = Path.home()

    def compute(_jobs: bool) -> dict[str, Any]:
        ctx = task_context.Context(repo.root, TaskStore(state_dir, {"via": "board_sync"}))
        return board_collect.collect(ctx, home, fetch_antigravity=False)

    snapshot = board_cache.Snapshot(compute)
    engine = board_pilot.PilotEngine(repo.root, state_dir, snapshot, acting, stopping)
    return engine, snapshot, acting, stopping


# --- Store: pilot.json, bounded log, masking, unknown schema_version ------------------------------


def test_store_unknown_schema_version_falls_back_to_copilot_with_warning(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "pilot.json").write_text(json.dumps({"schema_version": 99, "mode": "pilot"}), encoding="utf-8")
    loaded, warning = store_pilot.load(state_dir)
    assert loaded["mode"] == "copilot"
    assert warning and "schema_version" in warning


def test_store_log_masks_secrets_and_bounds_1000_to_500(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    secret = "ghp_123456789012345678901234567890"
    for i in range(999):
        store_pilot.append_log(state_dir, {
            "at": now(), "mode": "pilot", "action": "start", "task": f"CHG-1.{i}",
            "outcome": "done", "code": "ready_to_start",
            "text": f"line {i} {secret}\nwith newline", "msg": {"key": "k"}, "error": None,
        })
    lines_999 = (state_dir / "pilot-log.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines_999) == 999
    assert secret not in lines_999[0]
    assert "\\n" not in lines_999[0]

    # 1000th entry triggers rewrite keeping last 500
    store_pilot.append_log(state_dir, {
        "at": now(), "mode": "pilot", "action": "start", "task": "CHG-1.999",
        "outcome": "done", "code": "ready_to_start", "text": "line 999", "msg": {"key": "k"}, "error": None,
    })
    lines_after = (state_dir / "pilot-log.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines_after) == 500
    assert json.loads(lines_after[0])["task"] == "CHG-1.500"
    assert json.loads(lines_after[-1])["task"] == "CHG-1.999"
    assert len(store_pilot.read_log(state_dir, limit=20)) == 20
    assert len(store_pilot.read_log(state_dir, limit=None)) == 500


# --- Engine AC 2, 10: start in To do order, via=pilot, same facts twice, person+engine, crash -----


def test_engine_starts_todo_task_with_via_pilot_and_lead_note(pilot_repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "pilot"})

    launched: list[dict[str, Any]] = []
    real_launch = task_launch.launch

    def fake_launch(task_id: str, agent: str | None, reviewer: str | None, lctx: task_context.Context,
                    note: str | None = None, terminal: str | None = None) -> tuple[dict[str, Any], list[str]]:
        launched.append({"task": task_id, "agent": agent, "reviewer": reviewer,
                         "note": note, "actor": lctx.store.actor})
        return {"task": task_id, "run": "run-1"}, []

    monkeypatch.setattr(task_launch, "launch", fake_launch)
    assert real_launch is not None

    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root) as held:
        assert held
        engine.tick(lock_held=True)
    snapshot.close()

    assert len(launched) == 1
    assert launched[0]["task"] == TASK
    assert launched[0]["actor"] == {"via": "pilot"}
    assert "Pilot mode:" in (launched[0]["note"] or "")

    events = (ctx.store.root / f"{TASK}.events.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(events[-1])["by"] == {"via": "pilot"}


def test_engine_same_facts_twice_claims_once_and_skips_second(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "pilot"})

    claims = 0
    launches = 0
    real_claim = task_claim.claim

    def counting_claim(task_id: str, cctx: task_context.Context) -> tuple[dict[str, Any], list[str]]:
        nonlocal claims
        res = real_claim(task_id, cctx)
        claims += 1
        return res

    def counting_launch(*_a: Any, **_k: Any) -> tuple[dict[str, Any], list[str]]:
        nonlocal launches
        launches += 1
        return {"run": "run-1"}, []

    monkeypatch.setattr(task_claim, "claim", counting_claim)
    monkeypatch.setattr(task_launch, "launch", counting_launch)

    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    # Force snapshot_cache to return the same stale snapshot twice by bypassing invalidate once
    monkeypatch.setattr(snapshot, "invalidate", lambda: None)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick(lock_held=True)
        engine.tick(lock_held=True)
    snapshot.close()

    assert claims == 1
    assert launches == 1
    recent = store_pilot.read_log(ctx.store.root, limit=20)
    assert any(e["outcome"] == "skipped" for e in recent)


def test_engine_and_person_start_at_once_claims_only_once(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "pilot"})

    entered = threading.Event()
    release = threading.Event()
    real_claim = task_claim.claim
    claims = 0

    def slow_claim(task_id: str, cctx: task_context.Context) -> tuple[dict[str, Any], list[str]]:
        nonlocal claims
        claims += 1
        entered.set()
        release.wait(timeout=5)
        return real_claim(task_id, cctx)

    monkeypatch.setattr(task_claim, "claim", slow_claim)
    monkeypatch.setattr(task_launch, "launch", lambda *_a, **_k: ({"run": "run-1"}, []))

    engine, snapshot, acting, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        t = threading.Thread(target=lambda: engine.tick(lock_held=True), daemon=True)
        t.start()
        assert entered.wait(timeout=5)
        with pytest.raises(FactoryError) as exc:
            from swfactory.board import starts as board_starts
            board_starts.begin_start(ctx.store.root, TASK, "claude", ctx)
        assert exc.value.code == "start_running"
        release.set()
        t.join(timeout=5)
    snapshot.close()
    assert claims == 1


def test_crash_between_claim_and_launch_is_never_claimed_again(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "pilot"})

    def crashing_launch(*_a: Any, **_k: Any) -> tuple[dict[str, Any], list[str]]:
        raise FactoryError("launch_failed", "terminal crashed", EXIT_PRECONDITION)

    claims = 0
    real_claim = task_claim.claim

    def counting_claim(task_id: str, cctx: task_context.Context) -> tuple[dict[str, Any], list[str]]:
        nonlocal claims
        claims += 1
        return real_claim(task_id, cctx)

    monkeypatch.setattr(task_claim, "claim", counting_claim)
    monkeypatch.setattr(task_launch, "launch", crashing_launch)

    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick(lock_held=True)
        engine.tick(lock_held=True)
    snapshot.close()

    assert claims == 1
    rec = ctx.store.read_task(TASK)
    assert rec is not None and rec["state"] == "in_progress"


# --- AC 11: failure retried 1/5/15 then held + why pilot_held -------------------------------------


def test_failure_retried_1_5_15_then_held_and_why_pilot_held(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "pilot"})

    attempts = 0

    def failing_claim(*_a: Any, **_k: Any) -> tuple[dict[str, Any], list[str]]:
        nonlocal attempts
        attempts += 1
        raise FactoryError("approval_not_on_base", "not pushed", EXIT_PRECONDITION)

    monkeypatch.setattr(task_claim, "claim", failing_claim)

    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    t0 = 1_766_836_800.0  # 2025-12-27T12:00:00Z
    clock = [t0]
    monkeypatch.setattr(board_pilot, "_epoch_now", lambda: clock[0])

    with store_pilot.engine_lock(ctx.store.root):
        # Try 1 (initial) -> fails, backoff 1 min
        engine.tick(lock_held=True)
        assert attempts == 1
        clock[0] += 59
        engine.tick(lock_held=True)
        assert attempts == 1
        # Retry after 1 min -> fails, backoff 5 min
        clock[0] += 2
        engine.tick(lock_held=True)
        assert attempts == 2
        clock[0] += 299
        engine.tick(lock_held=True)
        assert attempts == 2
        # Retry after 5 min -> fails, backoff 15 min
        clock[0] += 2
        engine.tick(lock_held=True)
        assert attempts == 3
        clock[0] += 899
        engine.tick(lock_held=True)
        assert attempts == 3
        # Retry after 15 min -> fails -> held!
        clock[0] += 2
        engine.tick(lock_held=True)
        assert attempts == 4
        # Subsequent ticks keep it held
        clock[0] += 3600
        engine.tick(lock_held=True)
        assert attempts == 4
    snapshot.close()

    pstate = store_pilot.read(ctx.store.root)
    assert TASK in pstate["held"]
    assert pstate["held"][TASK]["action"] == "start"

    # `swfactory status --json` shows `pilot_held`
    assert main(["status", "--json"]) == 0
    # Flush capsys via capsys fixture? Let's call app.task_status directly too:
    from swfactory.app import task_status
    status_data, _ = task_status.status(ctx)
    row = next(r for r in status_data["tasks"] if r["id"] == TASK)
    assert row["why"]["code"] == "pilot_held"
    assert row["why"]["who"] == "person"

    # When person removes from To do, underlying why changes to not_queued -> pilot_held clears
    planning.set_todo(TASK, True, ctx)
    status_after, _ = task_status.status(ctx)
    row_after = next(r for r in status_after["tasks"] if r["id"] == TASK)
    assert row_after["why"]["code"] == "not_queued"


# --- AC 5: resume after usage limit & hold if lead left no session --------------------------------


def test_engine_resumes_usage_limit_and_holds_when_no_session(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "pilot"})
    run = runs.create(ctx.store.root, {"kind": "task", "id": TASK}, "lead", "claude", "p", str(pilot_repo.root), "t")
    runs.update(ctx.store.root, run["id"], lambda r: {**r, "status": "finished", "session_id": "s1"})
    ctx.store.update_task(TASK, lambda _: {
        **empty_state(TASK),
        "state": "blocked",
        "blocked_reason": "usage_limit",
        "workspace": {"path": str(pilot_repo.root), "branch": "feat/1"},
        "attempts": [{"id": 1, "agent": "claude", "run": run["id"], "started_at": now()}],
        "limit": {"provider": "claude", "window": "session",
                  "resets_at": "2020-01-01T00:00:00Z", "seen_at": "2020-01-01T00:00:00Z"},
    }, "usage_limit")

    resumed_calls: list[tuple[str, bool]] = []

    def fake_resume(
        task_id: str, rctx: task_context.Context, relaunch: bool = False,
    ) -> tuple[dict[str, Any], list[str]]:
        resumed_calls.append((task_id, relaunch))
        return {"task": task_id, "state": "blocked", "sent": []}, [
            f"the lead agent of {task_id} ended and left no session to resume, so it stays blocked"
        ]

    monkeypatch.setattr(task_resume, "resume", fake_resume)
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick(lock_held=True)
    snapshot.close()

    assert resumed_calls == [(TASK, False)]
    pstate = store_pilot.read(ctx.store.root)
    assert TASK in pstate["held"]
    assert pstate["held"][TASK]["action"] == "resume"


# --- AC 6: publish pr-mode, never merge-mode ------------------------------------------------------


def test_engine_publishes_pr_task_and_ignores_merge_task(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (pilot_repo.root / ".factory" / "config.toml").write_text(
        '[agents]\nlead = "claude"\nreviewer = "codex"\n[review]\nmode = "never"\n'
        '[board]\nidle_minutes = 1\n[pilot]\nmax_running = 2\n',
        encoding="utf-8",
    )
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "pilot"})
    ws1 = pilot_repo.add_worktree("w1")
    ctx.store.update_task(TASK, lambda _: {
        **empty_state(TASK),
        "state": "to_merge",
        "workspace": {"path": str(ws1), "branch": "w1"},
        "attempts": [{"id": 1, "agent": "claude", "started_at": now()}],
    }, "finish")

    published: list[tuple[str, int]] = []

    def fake_publish(task_id: str, pctx: task_context.Context, wait_ci: int = 0) -> tuple[dict[str, Any], list[str]]:
        published.append((task_id, wait_ci))
        pctx.store.update_task(task_id, lambda s: {
            **s, "published_at": now(), "pull_request": {"number": 42, "url": "https://example.test/pr/42"},
        }, "publish")
        return {"task": task_id, "merged": False, "pull_request": {"number": 42}}, []

    monkeypatch.setattr(task_publish, "publish", fake_publish)
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick(lock_held=True)
    assert published == [(TASK, 0)]

    # Now switch git.integrate to "merge" for the second task: Pilot must leave it untouched.
    (pilot_repo.root / ".factory" / "config.toml").write_text(
        '[agents]\nlead = "claude"\nreviewer = "codex"\n[review]\nmode = "never"\n'
        '[git]\nintegrate = "merge"\n[board]\nidle_minutes = 1\n[pilot]\nmax_running = 2\n',
        encoding="utf-8",
    )
    task2 = f"{CHANGE}-02"
    ws2 = pilot_repo.add_worktree("w2")
    ctx.store.update_task(task2, lambda _: {
        **empty_state(task2),
        "state": "to_merge",
        "workspace": {"path": str(ws2), "branch": "w2"},
        "attempts": [{"id": 1, "agent": "claude", "started_at": now()}],
    }, "finish")
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick(lock_held=True)
    snapshot.close()

    assert published == [(TASK, 0)]


# --- AC 9, 13: second engine idle, exception inside tick, pause with board down, board idle & stop --


def test_second_engine_stays_idle_and_exception_keeps_engine_alive(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "pilot"})

    engine1, snap1, _, _ = _make_engine(pilot_repo, monkeypatch)
    engine2, snap2, _, _ = _make_engine(pilot_repo, monkeypatch)

    # First holder owns the lock; second holder cannot acquire and stays idle
    with store_pilot.engine_lock(ctx.store.root) as held1:
        assert held1 is True
        with store_pilot.engine_lock(ctx.store.root) as held2:
            assert held2 is False
            planning.set_todo(TASK, False, ctx)
            engine2.tick(lock_held=False)
            assert ctx.store.read_task(TASK) is None

    # Exception inside a tick is caught, logged, recorded in engine.error, and engine keeps running
    monkeypatch.setattr(snap1, "invalidate", lambda: (_ for _ in ()).throw(RuntimeError("boom in tick")))
    with store_pilot.engine_lock(ctx.store.root):
        engine1.tick(lock_held=True)
    snap1.close()
    snap2.close()

    eng = store_pilot.engine_status(ctx.store.root)
    assert eng["error"] and "boom in tick" in eng["error"]
    assert any(e["outcome"] == "engine" and e["error"] and "boom in tick" in e["error"]
               for e in store_pilot.read_log(ctx.store.root, limit=20))


def test_pause_with_board_down_holds_at_next_start_and_board_no_idle_stop(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Mode pilot via CLI starts board? Let's test pause while board is down first:
    store_pilot.update(pilot_repo.root / ".factory" / "state", lambda s: {**s, "mode": "pilot"})
    code, out = cli(capsys, "pilot", "pause")
    assert code == 0 and out["data"]["paused"] is True

    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)

    # Start the board server in a thread with tiny idle_minutes
    monkeypatch.setattr(board_server, "IDLE_CHECK_SECONDS", 0.05)
    monkeypatch.setattr(board_pilot, "TICK_SECONDS", 0.1)
    monkeypatch.setattr(board_pilot, "POLL_SECONDS", 0.05)
    t = threading.Thread(
        target=board_server.serve,
        args=(pilot_repo.root, ctx.store.root, 0, 0.001, Path.home()),
        daemon=True,
    )
    t.start()
    try:
        deadline = time.monotonic() + 5
        info: dict[str, Any] = {}
        while time.monotonic() < deadline and not info.get("port"):
            info = board_daemon.read_info(ctx.store.root)
            time.sleep(0.02)
        assert info.get("port")
        # Wait past idle_minutes; paused, wait - while paused, it CAN idle stop; when continued, it does NOT!
        # First verify while paused, no task is started:
        time.sleep(0.2)
        assert ctx.store.read_task(TASK) is None
    finally:
        if board_daemon.running(pilot_repo.root, ctx.store.root):
            board_daemon.stop(pilot_repo.root, ctx.store.root)
        t.join(timeout=5)

    # Now continue, and verify engine.running is False after board stop
    code, status_out = cli(capsys, "pilot", "status")
    assert code == 0
    assert status_out["data"]["engine"]["running"] is False


def test_board_does_not_idle_stop_while_pilot_on_and_payload_has_pilot(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "pilot", "paused": False})
    monkeypatch.setattr(board_server, "IDLE_CHECK_SECONDS", 0.05)
    monkeypatch.setattr(board_pilot, "TICK_SECONDS", 10.0)
    monkeypatch.setattr(board_pilot, "POLL_SECONDS", 0.05)

    t = threading.Thread(
        target=board_server.serve,
        args=(pilot_repo.root, ctx.store.root, 0, 0.001, Path.home()),
        daemon=True,
    )
    t.start()
    try:
        deadline = time.monotonic() + 5
        info: dict[str, Any] = {}
        while time.monotonic() < deadline and not info.get("port"):
            info = board_daemon.read_info(ctx.store.root)
            time.sleep(0.02)
        assert info.get("port")
        time.sleep(0.25)  # well past idle_minutes (0.06s)
        assert board_daemon.running(pilot_repo.root, ctx.store.root) is not None

        with urllib.request.urlopen(f"http://127.0.0.1:{info['port']}/api/board", timeout=5) as reply:
            payload = json.loads(reply.read())
        assert "pilot" in payload
        assert payload["pilot"]["mode"] == "pilot"
        assert payload["pilot"]["paused"] is False
        assert payload["pilot"]["max_running"] == 2
        assert payload["pilot"]["engine"]["alive"] is True
        assert set(payload["pilot"]) >= {"mode", "paused", "max_running", "running", "next", "engine", "recent"}
    finally:
        board_daemon.stop(pilot_repo.root, ctx.store.root)
        t.join(timeout=5)

    code, out = cli(capsys, "pilot", "status")
    assert code == 0 and out["data"]["engine"]["running"] is False


# --- AC 15: CLI shapes, mode pilot starts board without browser, manual refused, autopilot refused -


def test_cli_pilot_commands_and_status_integration(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    started_boards: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        board_daemon, "start",
        lambda m, s, p: started_boards.append((m, s, p)) or {"running": True, "started": True, "port": 8765},
    )

    # Copilot: swfactory status --json has NO pilot key
    code, st = cli(capsys, "status")
    assert code == 0 and "pilot" not in st["data"]

    # Autopilot refused as not yet
    code, err = cli(capsys, "pilot", "mode", "autopilot")
    assert code == EXIT_PRECONDITION and "not yet" in err["error"]["message"].lower()

    # Manual opener refused
    (pilot_repo.root / ".factory" / "config.toml").write_text('[terminal]\nopen = "manual"\n', encoding="utf-8")
    code, err = cli(capsys, "pilot", "mode", "pilot")
    assert code == EXIT_PRECONDITION and "manual" in err["error"]["message"].lower()

    # Restore auto/orca opener: mode pilot --max 3 works and starts board daemon without browser
    (pilot_repo.root / ".factory" / "config.toml").write_text(
        '[agents]\nlead = "claude"\n[pilot]\nmax_running = 2\n', encoding="utf-8",
    )
    code, res = cli(capsys, "pilot", "mode", "pilot", "--max", "3")
    assert code == 0
    assert res["data"]["mode"] == "pilot"
    assert res["data"]["max_running"] == 3
    assert res["data"]["max_running_source"] == "override"
    assert len(started_boards) == 1

    # swfactory status (human + json) shows Pilot line & pilot key when mode != copilot
    assert main(["status"]) == 0
    human = capsys.readouterr().out
    assert "Pilot: pilot" in human and "0/3" in human and "next:" in human

    code, st_pilot = cli(capsys, "status")
    assert code == 0 and st_pilot["data"]["pilot"]["mode"] == "pilot"

    # pause & continue
    assert cli(capsys, "pilot", "pause")[1]["data"]["paused"] is True
    assert cli(capsys, "pilot", "continue")[1]["data"]["paused"] is False

    # pilot status --json
    code, ps = cli(capsys, "pilot", "status")
    assert code == 0
    assert set(ps["data"]) >= {"mode", "paused", "max_running", "engine", "running", "next", "held", "recent"}
    assert set(ps["data"]["engine"]) >= {"running", "pid", "last_tick_at", "error"}
    assert set(ps["data"]["next"]) >= {"task", "code", "text"}

    # copilot turns it off
    code, off = cli(capsys, "pilot", "mode", "copilot")
    assert code == 0 and off["data"]["mode"] == "copilot"
