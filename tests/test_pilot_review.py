"""Pilot engine under a person's clicks, long actions, a broken pilot.json and the honest log."""

from __future__ import annotations

# ruff: noqa: F811 - `pilot_repo` is the imported fixture
import itertools
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import CHANGE, TASK
from launcher_support import wait_for
from test_pilot_engine import _ctx, _make_engine, pilot_repo  # noqa: F401

from swfactory.app.design import planning
from swfactory.app.task import claim as task_claim
from swfactory.app.task import launch as task_launch
from swfactory.board import cache as board_cache
from swfactory.board import collect as board_collect
from swfactory.board import jobs as board_jobs
from swfactory.board import pilot as board_pilot
from swfactory.cli.dispatch import main
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import pilot as store_pilot
from swfactory.store.state import empty_state, now


def _queued(pilot_repo: Any, monkeypatch: pytest.MonkeyPatch, mode: str = "autopilot") -> tuple[Any, ...]:
    ctx = _ctx(pilot_repo)
    planning.set_todo(TASK, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": mode})
    monkeypatch.setattr(task_launch, "launch", lambda *_a, **_k: ({"run": "run-1"}, []))
    engine, snapshot, acting, _ = _make_engine(pilot_repo, monkeypatch)
    return ctx, engine, snapshot, acting


def _after_snapshot(monkeypatch: pytest.MonkeyPatch, snapshot: board_cache.Snapshot, then: Any) -> None:
    """Run `then` between the board the engine reads and its action."""
    real = snapshot.data

    def data(*args: Any, **kwargs: Any) -> dict[str, Any]:
        got = real(*args, **kwargs)
        then()
        return got

    monkeypatch.setattr(snapshot, "data", data)


@pytest.mark.parametrize("change", ["pause", "copilot"])
def test_pause_or_copilot_after_the_decision_stops_the_action(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    from swfactory.app.pilot import pilot as app_pilot

    ctx, engine, snapshot, _ = _queued(pilot_repo, monkeypatch)
    _after_snapshot(monkeypatch, snapshot, lambda: app_pilot.set_paused(ctx, True) if change == "pause"
                    else app_pilot.set_mode(ctx, "copilot"))
    engine.tick()
    snapshot.close()
    assert ctx.store.read_task(TASK) is None
    assert not any(e.get("action") == "start" for e in store_pilot.read_log(ctx.store.root))


def test_places_are_counted_again_before_a_start(pilot_repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, engine, snapshot, _ = _queued(pilot_repo, monkeypatch)
    store_pilot.update(ctx.store.root, lambda s: {**s, "max_running": 1})
    _after_snapshot(monkeypatch, snapshot, lambda: ctx.store.update_task(
        f"{CHANGE}-02", lambda _: {**empty_state(f"{CHANGE}-02"), "state": "in_progress"}, "claim"))
    engine.tick()
    snapshot.close()
    assert ctx.store.read_task(TASK) is None


def test_failure_of_an_action_started_before_continue_writes_nothing(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from swfactory.app.pilot import pilot as app_pilot

    ctx, engine, snapshot, _ = _queued(pilot_repo, monkeypatch)

    def claim(*_a: Any, **_k: Any) -> tuple[dict[str, Any], list[str]]:
        app_pilot.set_paused(ctx, False)  # Continue while the action runs
        raise FactoryError("boom", "boom", EXIT_PRECONDITION)

    monkeypatch.setattr(task_claim, "claim", claim)
    engine.tick()
    snapshot.close()
    state = store_pilot.read(ctx.store.root)
    assert state["tries"] == {} and state["held"] == {}


def test_long_action_keeps_the_engine_running(pilot_repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, engine, snapshot, _ = _queued(pilot_repo, monkeypatch)
    clock = [time.time()]
    monkeypatch.setattr(board_pilot, "_epoch_now", lambda: clock[0])
    monkeypatch.setattr(board_pilot, "HEARTBEAT_SECONDS", 0.01)
    holder = ctx.store.root / "locks" / "pilot.holder"
    seen: list[str] = []

    def tick_at() -> str | None:
        try:
            return str(json.loads(holder.read_text())["last_tick_at"])
        except PermissionError:  # Windows: the heartbeat is replacing the file right now
            return None

    def slow_claim(*_a: Any, **_k: Any) -> tuple[dict[str, Any], list[str]]:
        seen.append(wait_for(tick_at, what="the holder"))  # written before the action
        clock[0] += 600
        seen.append(wait_for(lambda: (at := tick_at()) and at > seen[0] and at, what="a heartbeat in the action"))
        raise FactoryError("boom", "boom", EXIT_PRECONDITION)

    monkeypatch.setattr(task_claim, "claim", slow_claim)
    engine.tick()
    snapshot.close()
    assert seen[0] < seen[1] == json.loads(holder.read_text())["last_tick_at"]


def test_wait_between_ticks_ignores_a_clock_set_back(pilot_repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    engine._tick_seconds, engine._poll_seconds = 0.05, 0.01
    wall = itertools.count(10**6, -3600)
    monkeypatch.setattr(board_pilot, "_epoch_now", lambda: float(next(wall)))
    started = time.monotonic()
    waiter = threading.Thread(target=engine._wait_until_next, args=(engine._pilot_mtime(),), daemon=True)
    waiter.start()
    waiter.join(3)
    assert not waiter.is_alive() and time.monotonic() - started < 3
    snapshot.close()


def test_engine_reads_a_new_board_after_pilot_json_changes(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    computed: list[int] = []
    snapshot = board_cache.Snapshot(lambda: computed.append(1) or {"tasks": []})
    jobs = board_jobs.Jobs(pilot_repo.root, ctx.store.root)
    engine = board_pilot.PilotEngine(
        pilot_repo.root, ctx.store.root, snapshot, threading.Lock(), threading.Event(), jobs)
    engine.tick()
    seen = len(computed)
    engine.tick()
    assert len(computed) == seen  # nothing changed: the board kept is decided on
    store_pilot.update(ctx.store.root, lambda s: {**s, "revision": s["revision"] + 1})
    engine.tick()
    snapshot.close()
    assert len(computed) == seen + 1


def test_copilot_recovers_a_broken_pilot_json(pilot_repo: Any, capsys: pytest.CaptureFixture[str]) -> None:
    state_dir = pilot_repo.root / ".factory" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "pilot.json").write_text("{broken", encoding="utf-8")
    assert main(["pilot", "status"]) == 0
    assert "unreadable" in capsys.readouterr().out  # shown although the mode reads as Copilot
    assert main(["pilot", "mode", "autopilot", "--confirm"]) != 0
    assert main(["pilot", "mode", "copilot"]) == 0
    assert "pilot.json.bak" in capsys.readouterr().out
    assert (state_dir / "pilot.json.bak").read_text(encoding="utf-8") == "{broken"
    assert store_pilot.load(state_dir) == (store_pilot.read(state_dir), None)


def test_new_max_or_quota_keeps_holds_and_says_what_changed(pilot_repo: Any) -> None:
    from swfactory.app.pilot import pilot as app_pilot

    ctx = _ctx(pilot_repo)
    app_pilot.set_mode(ctx, "autopilot", confirm=True)
    held = {TASK: {"action": "start", "error": "boom", "at": now(), "code": "ready_to_start"}}
    store_pilot.update(ctx.store.root, lambda s: {**s, "held": held})
    app_pilot.set_mode(ctx, "autopilot", max_running=4)
    app_pilot.set_mode(ctx, "autopilot", quota_threshold=70)
    app_pilot.set_mode(ctx, "autopilot", quota_threshold=70)  # nothing changed: nothing said
    assert store_pilot.read(ctx.store.root)["held"] == held
    texts = [e["text"] for e in store_pilot.read_log(ctx.store.root)]
    assert texts[-2:] == ["Up to 4 at once.", "Quota threshold: 70 %."] and len(texts) == 3


def test_skipped_and_waiting_lines_say_what_happened_once(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, engine, snapshot, _ = _queued(pilot_repo, monkeypatch)
    code = ["agent_limited"]

    def claim(*_a: Any, **_k: Any) -> tuple[dict[str, Any], list[str]]:
        raise FactoryError(code[0], "limit", EXIT_PRECONDITION)

    monkeypatch.setattr(task_claim, "claim", claim)
    engine.tick()
    engine.tick()
    assert [e["outcome"] for e in store_pilot.read_log(ctx.store.root)].count("waiting") == 1
    code[0] = "task_not_ready"
    engine.tick()
    snapshot.close()
    assert store_pilot.read_log(ctx.store.root)[-1]["text"] == f"{TASK} is not ready any more."


def test_board_shows_the_action_that_is_running(pilot_repo: Any) -> None:
    ctx = _ctx(pilot_repo)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    board = board_collect.collect(ctx, Path.home(), fetch_usage=False, active_action=("merge", TASK))
    assert board["pilot"]["next"]["text"] == f"Merging {TASK}"


def test_a_task_whose_dependency_is_done_is_started(pilot_repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(pilot_repo)
    dependent = f"{CHANGE}-02"
    ctx.store.update_task(TASK, lambda _: {**empty_state(TASK), "state": "done", "merged_at": now()}, "merged")
    planning.set_todo(dependent, False, ctx)
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    monkeypatch.setattr(task_launch, "launch", lambda *_a, **_k: ({"run": "run-1"}, []))
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    snapshot.close()
    assert ctx.store.read_task(dependent) is not None, store_pilot.read_log(ctx.store.root)


def test_an_error_after_the_merge_is_not_logged_as_not_merged(
    pilot_repo: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx(pilot_repo)
    workspace = {"path": str(pilot_repo.add_worktree("w-done")), "branch": "w-done"}
    ctx.store.update_task(TASK, lambda _: {**empty_state(TASK), "state": "to_merge", "workspace": workspace}, "finish")
    store_pilot.update(ctx.store.root, lambda s: {
        **s, "mode": "autopilot",
        "tries": {f"{TASK} merge": {"count": 1, "at": "2026-01-01T00:00:00Z", "code": "finished"}},
    })

    def merged_then_fails(*_a: Any, **_k: Any) -> Any:
        ctx.store.update_task(TASK, lambda s: {**s, "state": "done", "merged_at": now()}, "merged")
        raise FactoryError("config_invalid", "bad placeholder", EXIT_PRECONDITION)

    monkeypatch.setattr(board_pilot.app_pilot, "execute_action", merged_then_fails)
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    snapshot.close()
    entry = next(e for e in store_pilot.read_log(ctx.store.root) if e["action"] == "merge")
    assert (entry["outcome"], entry["text"], entry["error"]) == ("done", f"Merged {TASK}.", "bad placeholder")
    state = store_pilot.read(ctx.store.root)
    assert state["tries"] == {} and state["held"] == {}


def test_merge_tries_keep_counting_when_the_merge_label_changes(pilot_repo: Any,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(pilot_repo)
    engine, snapshot, _, _ = _make_engine(pilot_repo, monkeypatch)
    revision = store_pilot.read(ctx.store.root)["revision"]
    engine._record_failure(TASK, "merge", "boom", "ready_to_merge", revision)
    engine._record_failure(TASK, "merge", "boom", "incoming_review_needed", revision)
    snapshot.close()
    assert store_pilot.read(ctx.store.root)["tries"][f"{TASK} merge"]["count"] == 2
