"""Integration tests for Pilot store, engine, board integration, and CLI."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import CHANGE, DESIGN, TASK, cli, set_home

from swfactory.app import task_context
from swfactory.app.design import planning
from swfactory.app.pilot import pilot as app_pilot
from swfactory.app.task import claim as task_claim
from swfactory.app.task import landing
from swfactory.app.task import launch as task_launch
from swfactory.app.task import publish as task_publish
from swfactory.app.task import resume as task_resume
from swfactory.app.task_context import Context
from swfactory.board import cache as board_cache
from swfactory.board import collect as board_collect
from swfactory.board import daemon as board_daemon
from swfactory.board import jobs as board_jobs
from swfactory.board import pilot as board_pilot
from swfactory.board import server as board_server
from swfactory.cli.dispatch import main
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import pilot as domain_pilot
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
        '[agents]\nlead = "claude"\nreviewer = "codex"\n[pilot]\nmax_running = 2\n',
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

    def compute() -> dict[str, Any]:
        ctx = task_context.Context(repo.root, TaskStore(state_dir, {"via": "board_sync"}))
        return board_collect.collect(ctx, home, fetch_usage=False)

    snapshot = board_cache.Snapshot(compute)
    jobs = board_jobs.Jobs(repo.root, state_dir)
    jobs.run_due = lambda: None  # type: ignore[method-assign]  # these tests set the state themselves
    engine = board_pilot.PilotEngine(repo.root, state_dir, snapshot, acting, stopping, jobs)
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


def test_append_log_and_read_log_tail_and_missing_newline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    log = store_pilot.log_path(state_dir)
    # Pre-populate 100 lines and end with a truncated crash line missing its final newline.
    padding = "x" * 120
    with log.open("w", encoding="utf-8", newline="\n") as f:
        for i in range(100):
            f.write(json.dumps({"at": now(), "mode": "pilot", "task": f"CHG-1.{i}", "text": padding}) + "\n")
        f.write('{"at": "broken-partial-line"')  # no trailing newline

    real_read_text = Path.read_text

    def forbid_full_read(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == log:
            raise AssertionError("should read tail instead of reading the whole pilot-log.jsonl")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", forbid_full_read)

    store_pilot.append_log(state_dir, {
        "at": now(), "mode": "pilot", "action": "start", "task": "CHG-1.100",
        "outcome": "done", "code": "ready_to_start", "text": "clean entry", "msg": {"key": "k"}, "error": None,
    })
    entries = store_pilot.read_log(state_dir, limit=5)
    assert len(entries) == 5
    assert entries[-1]["task"] == "CHG-1.100"
    assert entries[-2]["task"] == "CHG-1.99"


# --- Engine AC 2, 10: start in To do order, via=pilot, same facts twice, person+engine, crash -----


def test_engine_starts_todo_task_with_via_pilot(pilot_repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})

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
        engine.tick()
    snapshot.close()

    assert len(launched) == 1
    assert launched[0]["task"] == TASK
    assert launched[0]["actor"] == {"via": "pilot"}

    events = (ctx.store.root / f"{TASK}.events.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(events[-1])["by"] == {"via": "pilot"}


def test_engine_same_facts_twice_claims_once_and_skips_second(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})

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
        engine.tick()
        engine.tick()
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
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})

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
        t = threading.Thread(target=lambda: engine.tick(), daemon=True)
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
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})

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
        engine.tick()
        engine.tick()
    snapshot.close()

    assert claims == 1
    rec = ctx.store.read_task(TASK)
    assert rec is not None and rec["state"] == "in_progress"
    # the task is not left looking idle: it is held, and says why
    held = store_pilot.read(ctx.store.root)["held"][TASK]
    assert held["code"] == "agent_unknown" and "terminal crashed" in held["error"]
    code, out = cli_why(pilot_repo, ctx)
    assert code == "pilot_held" and "did not start" in out


def cli_why(repo: Any, ctx: task_context.Context) -> tuple[str, str]:
    """The `why` of the task as `swfactory status` computes it, and its words."""
    from swfactory.app.task import status as task_status

    rows = task_status.status(_ctx(repo))[0]["tasks"]
    found = next(r for r in rows if r["id"] == TASK)["why"]
    return found["code"], json.dumps(found)


# --- AC 11: failure retried 1/5/15 then held + why pilot_held -------------------------------------


def test_failure_retried_1_5_15_then_held_and_why_pilot_held(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})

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
        engine.tick()
        assert attempts == 1
        clock[0] += 59
        engine.tick()
        assert attempts == 1
        # Retry after 1 min -> fails, backoff 5 min
        clock[0] += 2
        engine.tick()
        assert attempts == 2
        clock[0] += 299
        engine.tick()
        assert attempts == 2
        # Retry after 5 min -> fails, backoff 15 min
        clock[0] += 2
        engine.tick()
        assert attempts == 3
        clock[0] += 899
        engine.tick()
        assert attempts == 3
        # Retry after 15 min -> fails -> held!
        clock[0] += 2
        engine.tick()
        assert attempts == 4
        # Subsequent ticks keep it held
        clock[0] += 3600
        engine.tick()
        assert attempts == 4
    snapshot.close()

    pstate = store_pilot.read(ctx.store.root)
    assert TASK in pstate["held"]
    assert pstate["held"][TASK]["action"] == "start"

    # `swfactory status --json` shows `pilot_held`
    assert main(["status", "--json"]) == 0
    # Flush capsys via capsys fixture? Let's call app.task_status directly too:
    from swfactory.app.task import status as task_status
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
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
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
        engine.tick()
    snapshot.close()

    assert resumed_calls == [(TASK, False)]
    pstate = store_pilot.read(ctx.store.root)
    assert TASK in pstate["held"]
    assert pstate["held"][TASK]["action"] == "resume"


# --- A merge the person asked for is served in Copilot ---------------------------------------------


def _finished_with_pr(pilot_repo: Any, ctx: task_context.Context, branch: str) -> None:
    ws = pilot_repo.add_worktree(branch)
    head = pilot_repo.commit("f.txt", "ok\n", "work", cwd=ws)
    from conftest import git
    git("push", "-q", "-u", "origin", branch, cwd=ws)
    from swfactory.adapters import github as swgithub
    swgithub.pr_create("main", branch, "t", "b", pilot_repo.root)
    ctx.store.update_task(TASK, lambda _: {
        **empty_state(TASK),
        "state": "to_merge",
        "workspace": {"path": str(ws), "branch": branch},
        "attempts": [{"id": 1, "agent": "claude", "started_at": now()}],
        "commits": [head],
        "published_at": "2026-12-27T11:00:00Z",
        "pull_request": {"number": 1, "url": "https://example.test/pr/1"},
    }, "finish")


def test_task_merge_is_served_in_copilot(
    pilot_repo: Any, fake_gh: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    (pilot_repo.root / ".factory" / "config.toml").write_text(
        '[agents]\nlead = "claude"\nreviewer = "codex"\n[review]\nmode = "never"\n', encoding="utf-8")
    monkeypatch.setattr(landing, "CI_GRACE_SECONDS", 0)
    started: list[Any] = []
    monkeypatch.setattr(board_daemon, "start", lambda m, s, p: started.append(s) or {"running": True})
    ctx = _ctx(pilot_repo)
    _finished_with_pr(pilot_repo, ctx, "w-ask")
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "pending"}])
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()  # nothing asked: Copilot does nothing
    assert not store_pilot.has_work(store_pilot.read(ctx.store.root))

    code, out = cli(capsys, "task", "merge", TASK)
    assert code == 0 and out["data"]["merge_requested"] is True and started, out
    assert store_pilot.has_work(store_pilot.read(ctx.store.root))  # the board stays up to serve it
    code, status = cli(capsys, "status")
    assert status["data"]["pilot"]["merge_requests"] == [TASK]
    assert next(t for t in status["data"]["tasks"] if t["id"] == TASK)["merge_requested"] is True
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()  # CI is running: the request waits
    assert ctx.store.read_task(TASK)["state"] == "to_merge"
    assert list(store_pilot.read(ctx.store.root)["merge_requests"]) == [TASK]

    from swfactory.board import watch as board_watch

    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "pass"}])
    board_watch.ci_cache.clear()
    snapshot.invalidate()
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    snapshot.close()
    assert ctx.store.read_task(TASK)["state"] == "done"
    assert store_pilot.read(ctx.store.root)["merge_requests"] == {}
    assert fake_gh.prs()[0]["state"] == "MERGED"


def test_task_merge_refuses_what_only_the_person_can_fix(
    pilot_repo: Any, fake_gh: Any, capsys: pytest.CaptureFixture[str],
) -> None:
    ctx = _ctx(pilot_repo)
    code, out = cli(capsys, "task", "merge", TASK)
    assert code == EXIT_PRECONDITION and out["error"]["code"] == "task_not_started", out
    _finished_with_pr(pilot_repo, ctx, "w-red")
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail"}])
    code, out = cli(capsys, "task", "merge", TASK)
    assert code == EXIT_PRECONDITION and out["error"]["code"] == "merge_blocked", out
    assert store_pilot.read(ctx.store.root)["merge_requests"] == {}


# --- AC 9, 13: second engine idle, exception inside tick, pause with board down, board stop --


def test_engine_lock_is_exclusive_and_exception_keeps_engine_alive(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})

    engine1, snap1, _, _ = _make_engine(pilot_repo, monkeypatch)

    # First holder owns the lock; a second one cannot acquire it
    with store_pilot.engine_lock(ctx.store.root) as held1:
        assert held1 is True
        with store_pilot.engine_lock(ctx.store.root) as held2:
            assert held2 is False

    planning.set_todo(TASK, False, ctx)

    # Exception inside a tick is caught, logged, recorded in engine.error, and engine keeps running
    monkeypatch.setattr(snap1, "invalidate", lambda: (_ for _ in ()).throw(RuntimeError("boom in tick")))
    with store_pilot.engine_lock(ctx.store.root):
        engine1.tick()
    snap1.close()

    eng = store_pilot.engine_status(ctx.store.root)
    assert eng["error"] and "boom in tick" in eng["error"]
    assert any(e["outcome"] == "engine" and e["error"] and "boom in tick" in e["error"]
               for e in store_pilot.read_log(ctx.store.root, limit=20))


def test_pause_with_board_down_holds_at_next_start(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Mode pilot via CLI starts board? Let's test pause while board is down first:
    store_pilot.update(pilot_repo.root / ".factory" / "state", lambda s: {**s, "mode": "autopilot"})
    code, out = cli(capsys, "pilot", "pause")
    assert code == 0 and out["data"]["paused"] is True

    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)

    # Start the board server in a thread
    monkeypatch.setattr(board_pilot, "TICK_SECONDS", 0.1)
    monkeypatch.setattr(board_pilot, "POLL_SECONDS", 0.05)
    t = threading.Thread(
        target=board_server.serve,
        args=(pilot_repo.root, ctx.store.root, 0, Path.home()),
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
        # While paused, no task is started:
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


def test_board_payload_has_pilot(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot", "paused": False})
    monkeypatch.setattr(board_pilot, "TICK_SECONDS", 10.0)
    monkeypatch.setattr(board_pilot, "POLL_SECONDS", 0.05)

    t = threading.Thread(
        target=board_server.serve,
        args=(pilot_repo.root, ctx.store.root, 0, Path.home()),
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
        with urllib.request.urlopen(f"http://127.0.0.1:{info['port']}/api/board", timeout=5) as reply:
            payload = json.loads(reply.read())
        assert "pilot" in payload
        assert payload["pilot"]["mode"] == "autopilot"
        assert payload["pilot"]["paused"] is True
        assert payload["pilot"]["max_running"] == 2
        assert payload["pilot"]["engine"]["alive"] is True
        assert set(payload["pilot"]) >= {"mode", "paused", "max_running", "running", "next", "engine", "recent"}
    finally:
        board_daemon.stop(pilot_repo.root, ctx.store.root)
        t.join(timeout=5)

    code, out = cli(capsys, "pilot", "status")
    assert code == 0 and out["data"]["engine"]["running"] is False


# --- AC 15: CLI shapes, autopilot starts the board without a browser, manual and unconfirmed refused -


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

    # Autopilot requires --confirm
    code, err = cli(capsys, "pilot", "mode", "autopilot")
    assert code == EXIT_PRECONDITION and err["error"]["code"] == "confirm_required"
    code, auto_res = cli(capsys, "pilot", "mode", "autopilot", "--confirm")
    assert code == 0 and auto_res["data"]["mode"] == "autopilot"
    assert len(started_boards) == 1
    started_boards.clear()

    # Manual opener refused
    (pilot_repo.root / ".factory" / "config.toml").write_text('[terminal]\nopen = "manual"\n', encoding="utf-8")
    code, err = cli(capsys, "pilot", "mode", "autopilot", "--confirm")
    assert code == EXIT_PRECONDITION and "manual" in err["error"]["message"].lower()

    # Restore auto/orca opener: mode autopilot --max 3 works and starts board daemon without browser
    (pilot_repo.root / ".factory" / "config.toml").write_text(
        '[agents]\nlead = "claude"\n[pilot]\nmax_running = 2\n', encoding="utf-8",
    )
    code, res = cli(capsys, "pilot", "mode", "autopilot", "--confirm", "--max", "3")
    assert code == 0
    assert res["data"]["mode"] == "autopilot"
    assert res["data"]["max_running"] == 3
    assert res["data"]["max_running_source"] == "override"
    assert len(started_boards) == 1

    # swfactory status (human + json) shows Pilot line & pilot key when mode != copilot
    assert main(["status"]) == 0
    human = capsys.readouterr().out
    assert "Pilot: autopilot" in human and "0/3" in human and "next:" in human

    code, st_pilot = cli(capsys, "status")
    assert code == 0 and st_pilot["data"]["pilot"]["mode"] == "autopilot"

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


def test_pilot_commands_that_start_the_board_leave_autopilot_running(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Like the real board: starting it pauses Autopilot (#511). The command that started it continues it.
    def start(main_checkout: Any, state_dir: Any, port: Any) -> dict[str, Any]:
        app_pilot.pause_on_board_start(Context(main_checkout, TaskStore(state_dir)))
        return {"running": True, "started": True, "port": 8765}

    monkeypatch.setattr(board_daemon, "start", start)
    code, res = cli(capsys, "pilot", "mode", "autopilot", "--confirm")
    assert code == 0 and res["data"]["paused"] is False
    assert cli(capsys, "pilot", "status")[1]["data"]["paused"] is False

    assert cli(capsys, "pilot", "pause")[1]["data"]["paused"] is True
    code, res = cli(capsys, "pilot", "continue")
    assert code == 0 and res["data"]["paused"] is False
    assert cli(capsys, "pilot", "status")[1]["data"]["paused"] is False

    # A board that was already running does not pause anything, so nothing is continued twice.
    monkeypatch.setattr(board_daemon, "start", lambda m, s, p: {"running": True, "started": False, "port": 8765})
    assert cli(capsys, "pilot", "pause")[1]["data"]["paused"] is True
    assert cli(capsys, "pilot", "continue")[1]["data"]["paused"] is False


# --- Autopilot merge, CI-fix relaunch, lock retry, same next --------------------------------------


def test_engine_autopilot_merges_pr_task_without_acting_lock_and_waits_on_ci(
    pilot_repo: Any, fake_gh: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (pilot_repo.root / ".factory" / "config.toml").write_text(
        '[agents]\nlead = "claude"\nreviewer = "codex"\n[review]\nmode = "never"\n'
        '[pilot]\nmax_running = 2\n',
        encoding="utf-8",
    )
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    ws = pilot_repo.add_worktree("w-merge")
    pilot_repo.commit("f.txt", "ok\n", "work", cwd=ws)
    head = pilot_repo.commit("f2.txt", "ok2\n", "more", cwd=ws)
    from conftest import git
    git("push", "-q", "-u", "origin", "w-merge", cwd=ws)
    from swfactory.adapters import github as swgithub
    swgithub.pr_create("main", "w-merge", "t", "b", pilot_repo.root)
    ctx.store.update_task(TASK, lambda _: {
        **empty_state(TASK),
        "state": "to_merge",
        "workspace": {"path": str(ws), "branch": "w-merge"},
        "attempts": [{"id": 1, "agent": "claude", "started_at": now()}],
        "commits": [head],
        "published_at": "2026-12-27T11:00:00Z",
        "pull_request": {"number": 1, "url": "https://example.test/pr/1"},
    }, "finish")

    # 1. CI pending -> merge not called (why = ci_running)
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "pending"}])
    engine, snapshot, acting, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    assert ctx.store.read_task(TASK)["state"] == "to_merge"

    # 2. Simulate CI running during publish(..., merge=True) (e.g. landing reports CI still running): wait, no failure
    real_publish = task_publish.publish
    lock_states: list[bool] = []

    def pending_publish(tid: str, pctx: task_context.Context, wait_ci: int = 0, merge: bool = False):
        lock_states.append(acting.locked())
        assert merge is True
        return {
            "task": tid, "branch": "w-merge",
            "pull_request": {"number": 1}, "merged": False, "state": "to_merge",
            "ci": {"status": "pending", "failed": [], "pending": ["test"]},
            "next_step": "PR #1 was not merged: CI is still running (test)", "reason": "ci_pending",
        }, []

    from swfactory.board import watch as board_watch

    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "pass"}])
    board_watch.ci_cache.clear()
    monkeypatch.setattr(task_publish, "publish", pending_publish)
    snapshot.invalidate()  # CI changed on GitHub: the next board shows it
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    assert lock_states == [False]  # click lock NOT held while merging!
    pstate = store_pilot.read(ctx.store.root)
    assert pstate["tries"] == {} and pstate["held"] == {}
    assert any(e["outcome"] == "waiting" for e in store_pilot.read_log(ctx.store.root, limit=10))

    # 3. Now real publish merges it!
    monkeypatch.setattr(task_publish, "publish", real_publish)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    snapshot.close()
    assert ctx.store.read_task(TASK)["state"] == "done"
    assert fake_gh.prs()[0]["state"] == "MERGED"
    assert any(e["outcome"] == "done" and e["action"] == "merge" and f"Merged {TASK}." in e["text"]
               for e in store_pilot.read_log(ctx.store.root, limit=10))


def _red_ci_task(pilot_repo: Any, fake_gh: Any) -> task_context.Context:
    """A published task whose CI failed, in Autopilot mode."""
    (pilot_repo.root / ".factory" / "config.toml").write_text(
        '[agents]\nlead = "claude"\nreviewer = "codex"\n[review]\nmode = "never"\n'
        '[git]\nci_fix = "once"\n[pilot]\nmax_running = 2\n',
        encoding="utf-8",
    )
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    ws = pilot_repo.add_worktree("w-ci")
    head = pilot_repo.commit("f.txt", "bad\n", "work", cwd=ws)
    from conftest import git
    git("push", "-q", "-u", "origin", "w-ci", cwd=ws)
    from swfactory.adapters import github as swgithub
    swgithub.pr_create("main", "w-ci", "t", "b", pilot_repo.root)
    run = runs.create(ctx.store.root, {"kind": "task", "id": TASK}, "lead", "codex", "p", str(ws), "t")
    runs.update(ctx.store.root, run["id"], lambda r: {**r, "status": "finished", "ended_at": now()})
    ctx.store.update_task(TASK, lambda _: {
        **empty_state(TASK),
        "state": "to_merge",
        "workspace": {"path": str(ws), "branch": "w-ci"},
        "attempts": [{"id": 1, "agent": "codex", "reviewer": "claude", "run": run["id"], "started_at": now()}],
        "commits": [head],
        "published_at": "2026-12-27T11:00:00Z",
        "pull_request": {"number": 1, "url": "https://example.test/pr/1"},
    }, "finish")

    job_url = "https://github.com/example/repo/actions/runs/100/job/11111"
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": job_url, "workflow": "CI"}])
    fake_gh.set_job_log("11111", "AssertionError: boom\n")
    return ctx


def test_engine_ci_fix_relaunches_previous_agent_and_skips_when_spent(
    pilot_repo: Any, fake_gh: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _red_ci_task(pilot_repo, fake_gh)
    store_pilot.update(ctx.store.root, lambda s: {**s, "lead": "antigravity", "reviewer": "antigravity"})

    launched: list[dict[str, Any]] = []

    def fake_launch(task_id: str, agent: str | None, reviewer: str | None, lctx: task_context.Context,
                    note: str | None = None, terminal: str | None = None) -> tuple[dict[str, Any], list[str]]:
        launched.append({"task": task_id, "agent": agent, "reviewer": reviewer, "actor": lctx.store.actor})
        return {"task": task_id, "run": "run-ci-1"}, []

    monkeypatch.setattr(task_launch, "launch", fake_launch)
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    assert len(launched) == 1
    assert launched[0]["agent"] == "codex"
    assert launched[0]["reviewer"] is None  # the launch keeps the previous attempt's, over this computer's
    assert launched[0]["actor"] == {"via": "pilot"}
    rec = ctx.store.read_task(TASK)
    assert rec["state"] == "in_progress"
    assert rec["ci_fix"]["checks"] == ["test"]
    assert any(e["outcome"] == "done" and e["action"] == "ci_fix" and f"Fixing CI of {TASK}." in e["text"]
               for e in store_pilot.read_log(ctx.store.root, limit=10))

    # Finish again with failed CI: spent try -> nothing happens!
    ctx.store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "finish")
    ctx.store.release_claim(TASK)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    snapshot.close()
    assert len(launched) == 1
    assert ctx.store.read_task(TASK)["state"] == "to_merge"


def test_engine_ci_fix_that_does_not_launch_keeps_the_try_and_holds(
    pilot_repo: Any, fake_gh: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _red_ci_task(pilot_repo, fake_gh)

    def failing_launch(*_a: Any, **_k: Any) -> Any:
        raise FactoryError("launch_failed", "terminal crashed", EXIT_PRECONDITION)

    monkeypatch.setattr(task_launch, "launch", failing_launch)
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    snapshot.close()

    rec = ctx.store.read_task(TASK)
    assert rec["state"] == "in_progress" and "ci_fix" not in rec
    state = store_pilot.read(ctx.store.root)
    assert state["held"][TASK]["action"] == "ci_fix" and state["tries"] == {}
    assert cli_why(pilot_repo, ctx)[0] == "pilot_held"


def test_engine_thread_retries_lock_and_takes_over_when_released(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    monkeypatch.setattr(task_launch, "launch", lambda *_a, **_k: ({"run": "run-1"}, []))

    engine, snapshot, _, stopping = _make_engine(pilot_repo, monkeypatch)
    engine._tick_seconds = 0.05
    engine._poll_seconds = 0.02

    # Another holder holds pilot.lock while engine thread starts
    cm = store_pilot.engine_lock(ctx.store.root)
    held = cm.__enter__()
    assert held is True
    thread = engine.start()
    try:
        time.sleep(0.15)
        # Engine did not acquire lock, so task was not started and holder file was not written
        assert ctx.store.read_task(TASK) is None
        assert store_pilot.engine_status(ctx.store.root)["running"] is False

        # Release the first lock: engine retries on next tick, acquires lock, and starts task!
        cm.__exit__(None, None, None)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and ctx.store.read_task(TASK) is None:
            time.sleep(0.03)
        assert ctx.store.read_task(TASK) is not None
        assert store_pilot.engine_status(ctx.store.root)["running"] is True
    finally:
        stopping.set()
        engine.wake()
        thread.join(timeout=5)
        snapshot.close()


def test_board_pilot_status_and_status_give_same_next(
    pilot_repo: Any, capsys: pytest.CaptureFixture[str],
) -> None:
    from swfactory.app.pilot import pilot as app_pilot
    from swfactory.app.task import status as task_status

    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})

    def check_same() -> None:
        board_nxt = board_collect.collect(ctx, Path.home(), fetch_usage=False)["pilot"]["next"]
        pilot_nxt = app_pilot.status(ctx)[0]["next"]
        status_nxt = task_status.status(ctx)[0]["pilot"]["next"]
        assert (board_nxt["task"], board_nxt["code"], board_nxt["text"]) == (
            pilot_nxt["task"], pilot_nxt["code"], pilot_nxt["text"],
        ) == (
            status_nxt["task"], status_nxt["code"], status_nxt["text"],
        )

    # 1. Empty To do
    check_same()
    # 2. Task ready in To do
    planning.set_todo(TASK, False, ctx)
    check_same()
    # 3. Dependent task in To do (waiting_dependency)
    planning.set_todo(f"{CHANGE}-02", False, ctx)
    planning.set_todo(TASK, True, ctx)
    check_same()
    # 4. Held task
    store_pilot.update(ctx.store.root, lambda s: {
        **s, "held": {f"{CHANGE}-02": {"action": "start", "error": "boom", "at": now(), "code": "waiting_dependency"}},
    })
    check_same()


def test_pilot_tick_does_not_invalidate_or_reparse_when_idle(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})

    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    snapshot.data(fresh=True)
    body0, etag0 = snapshot.get()

    invalidations = 0
    real_invalidate = snapshot.invalidate

    def counted_invalidate() -> None:
        nonlocal invalidations
        invalidations += 1
        real_invalidate()

    monkeypatch.setattr(snapshot, "invalidate", counted_invalidate)
    no_json = type(
        "NoJson", (), {"loads": lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("unexpected json.loads"))},
    )()
    monkeypatch.setattr(board_pilot, "json", no_json, raising=False)

    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    assert invalidations == 0
    assert snapshot.get() == (body0, etag0)
    snapshot.close()


@pytest.mark.parametrize("code", ["ci_pending", "turn_busy", "base_moved", "scanning_pending", "incoming_review"])
def test_merge_wait_follows_the_reason_code_not_the_words(code: str) -> None:
    assert board_pilot._merge_wait_reason({"reason": code, "next_step": "reworded"})


def test_merge_failure_reason_code_is_not_a_wait() -> None:
    assert board_pilot._merge_wait_reason({"reason": "ci_failed", "next_step": "CI is still running"}) is None


def test_a_failed_verify_before_the_merge_is_a_failure_and_a_running_one_a_wait() -> None:
    assert board_pilot._merge_wait_reason({"reason": "verify_failed", "next_step": "run task rework"}) is None
    assert "verify_running" in board_pilot._WAIT_CODES


def test_autopilot_retries_a_task_pushed_without_a_pull_request() -> None:
    task = SimpleNamespace(id=TASK, why_code="pushed_no_pr", published_at=None)
    facts = SimpleNamespace(landing_task=None, tasks=(task,))
    hit = domain_pilot._rule_merge(facts, {"mode": "autopilot"}, now())  # type: ignore[arg-type]
    assert hit is not None and (hit.action, hit.task) == ("merge", TASK)


@pytest.mark.parametrize("code", ["ci_cancelled", "ci_log_unavailable"])
def test_permanent_ci_fix_refusal_is_held_at_once(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch, code: str,
) -> None:
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)

    def refuse(*_: Any, **__: Any) -> Any:
        raise FactoryError(code, "cannot be fixed", 3)

    monkeypatch.setattr(board_pilot.app_pilot, "execute_action", refuse)
    decision = {"action": "ci_fix", "task": TASK, "why_code": "ci_failed"}
    engine._run_action(decision, store_pilot.read(ctx.store.root), ctx, now())
    snapshot.close()
    state = store_pilot.read(ctx.store.root)
    assert state["held"][TASK]["code"] == "ci_failed" and state["tries"] == {}


def test_engine_launches_with_the_agents_chosen_on_this_computer(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot", "lead": "codex", "reviewer": "antigravity"})
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    snapshot.close()
    attempt = ctx.store.read_task(TASK)["attempts"][-1]
    assert (attempt["agent"], attempt["reviewer"], attempt["reviewer_source"]) == ("codex", "antigravity", "machine")
