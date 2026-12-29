"""Board background failures: visible, isolated, deduplicated, and masked (#519)."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

import pytest
from test_board import home, live, post  # noqa: F401 (fixtures)

from swfactory.app import limits, planning, quick_records, sync, task_merges, task_remote_checks
from swfactory.app.task_context import Context
from swfactory.board import audit as board_audit
from swfactory.board import cache as board_cache
from swfactory.board import collect as board_collect
from swfactory.board import daemon
from swfactory.board import merges as board_merges
from swfactory.board import server as board_server
from swfactory.board import watch as board_watch
from swfactory.core.output import EXIT_ERROR, FactoryError, capture_errors
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore

TOKEN_LIKE = "ghp_" + "a1b2c3d4e5" * 3


def _get_json(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as reply:
            return reply.status, json.loads(reply.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_failing_job_isolated_masked_and_no_rerun_storm(project, home, monkeypatch):  # noqa: F811
    state = project.root / ".factory" / "state"
    fetch_calls = 0
    merges_calls = 0

    def failing_fetch(*_args, **_kwargs):
        nonlocal fetch_calls
        fetch_calls += 1
        raise RuntimeError(f"fetch boom {TOKEN_LIKE}")

    def working_merges(_ctx):
        nonlocal merges_calls
        merges_calls += 1
        return [f"merge warning {TOKEN_LIKE}"]

    monkeypatch.setattr(sync, "fetch", failing_fetch)
    monkeypatch.setattr(task_merges, "record_merges", working_merges)
    monkeypatch.setattr(task_remote_checks, "record_deploys", lambda _ctx: [])
    monkeypatch.setattr(planning, "close_approved_designers", lambda _ctx: None)
    monkeypatch.setattr(board_merges, "watch_merges", lambda *_a, **_kw: [])
    orig_snapshot = board_cache.Snapshot
    monkeypatch.setattr(board_cache, "Snapshot",
                        lambda compute, **kw: orig_snapshot(compute, interval=0.05, **kw))

    # Start the server directly with a short cache interval.
    import threading

    from swfactory.board import daemon

    thread = threading.Thread(target=board_server.serve, args=(project.root, state, 0, home), daemon=True)
    thread.start()
    info = {}
    try:
        deadline = time.monotonic() + 10
        while not info and time.monotonic() < deadline:
            info = daemon.read_info(state)
            time.sleep(0.02)
        assert info, "board did not start"

        # First GET builds without jobs; second GET after CACHE_SECONDS triggers background refresh with jobs=True.
        status, body = _get_json(info["url"] + "api/board")
        assert status == 200 and "tasks" in body

        for _ in range(4):
            time.sleep(0.08)
            status, body = _get_json(info["url"] + "api/board")
            assert status == 200 and "tasks" in body
        # Give background refresh a moment to finish.
        time.sleep(0.1)
    finally:
        if info:
            daemon.stop(project.root, state)
        thread.join(timeout=10)

    assert fetch_calls == 1, f"failing job reran {fetch_calls} times (rerun storm)"
    assert merges_calls == 1, "subsequent job did not run after earlier job raised"

    board_log = (state / "board.log").read_text(encoding="utf-8")
    assert TOKEN_LIKE not in board_log
    assert "fetch boom" in board_log
    assert "merge warning" in board_log

    pilot_entries = store_pilot.read_log(state, limit=None)
    assert pilot_entries, "expected Activity/engine entries for background failures"
    assert all(TOKEN_LIKE not in json.dumps(e) for e in pilot_entries)
    assert any(e.get("outcome") == "engine" and e.get("error") and "fetch boom" in e["error"] for e in pilot_entries)
    assert any(e.get("outcome") == "engine" and e.get("error") and "merge warning" in e["error"] for e in pilot_entries)


def test_fetch_warning_logged_once(tmp_path):
    assert board_audit.log_failure(tmp_path, "sync.fetch", f"could not fetch origin: {TOKEN_LIKE}") is True
    assert board_audit.log_failure(tmp_path, "sync.fetch", f"could not fetch origin: {TOKEN_LIKE}") is False

    board_log = (tmp_path / "board.log").read_text(encoding="utf-8").splitlines()
    error_lines = [line for line in board_log if " error " in line]
    assert len(error_lines) == 1
    assert TOKEN_LIKE not in error_lines[0]
    assert "could not fetch origin:" in error_lines[0]

    pilot_entries = store_pilot.read_log(tmp_path, limit=None)
    assert len(pilot_entries) == 1
    assert pilot_entries[0]["outcome"] == "engine"
    assert TOKEN_LIKE not in pilot_entries[0]["error"]


def test_endpoints_unexpected_error_return_json_500_masked(live, monkeypatch):  # noqa: F811
    url, token, state = live
    from swfactory.board import details, timeline

    monkeypatch.setattr(details, "design_text", lambda *_a, **_kw: (_ for _ in ()).throw(
        RuntimeError(f"design boom {TOKEN_LIKE}")))
    monkeypatch.setattr(details, "task_tokens", lambda *_a, **_kw: (_ for _ in ()).throw(
        RuntimeError(f"tokens boom {TOKEN_LIKE}")))
    monkeypatch.setattr(timeline, "task_timeline", lambda *_a, **_kw: (_ for _ in ()).throw(
        RuntimeError(f"timeline boom {TOKEN_LIKE}")))

    status, body = _get_json(url + "api/design?change=CHG-0001")
    assert status == 500
    assert TOKEN_LIKE not in body["error"]
    assert "Traceback" not in body["error"]
    assert "design boom" in body["error"]

    status, body = _get_json(url + "api/tokens?task=CHG-0001-01", headers={daemon.TOKEN_HEADER: token})
    assert status == 500
    assert TOKEN_LIKE not in body["error"]
    assert "tokens boom" in body["error"]

    status, body = _get_json(url + "api/timeline?task=CHG-0001-01", headers={daemon.TOKEN_HEADER: token})
    assert status == 500
    assert TOKEN_LIKE not in body["error"]
    assert "timeline boom" in body["error"]

    monkeypatch.setattr(planning, "set_todo", lambda *_a, **_kw: (_ for _ in ()).throw(
        RuntimeError(f"action boom {TOKEN_LIKE}")))
    status, body = post(url + board_server.TODO_TASK[1:], {"task": "CHG-0001-01"}, token)
    assert status == 500
    assert TOKEN_LIKE not in json.dumps(body)

    board_log = (state / "board.log").read_text(encoding="utf-8")
    assert TOKEN_LIKE not in board_log
    assert "Traceback" not in board_log
    assert "design boom" in board_log
    assert "tokens boom" in board_log
    assert "timeline boom" in board_log
    assert "action boom" in board_log


def test_cache_refresh_error_logged_once_per_distinct_error(tmp_path):
    calls = 0

    def compute(jobs: bool) -> dict:
        nonlocal calls
        calls += 1
        if jobs:
            raise RuntimeError(f"refresh boom {TOKEN_LIKE}")
        return {"tasks": []}

    snap = board_cache.Snapshot(
        compute, interval=60.0,
        on_error=lambda msg: board_audit.log_failure(tmp_path, "refresh", msg),
    )
    snap.get()
    snap._refresh(0)
    snap._refresh(0)
    body, _ = snap.get()
    parsed = json.loads(body.decode("utf-8"))
    assert "refresh_error" in parsed
    assert TOKEN_LIKE not in parsed["refresh_error"]

    board_log = (tmp_path / "board.log").read_text(encoding="utf-8").splitlines()
    assert len([line for line in board_log if "refresh boom" in line]) == 1
    assert TOKEN_LIKE not in "\n".join(board_log)


def test_handle_error_names_the_error_but_never_its_message(capsys):
    srv = board_server._Server.__new__(board_server._Server)
    try:
        raise ValueError(f"secret {TOKEN_LIKE}")
    except ValueError:
        srv.handle_error(None, ("127.0.0.1", 12345))
    err = capsys.readouterr().err
    assert "ValueError" in err and "test_board_failures.py" in err
    assert TOKEN_LIKE not in err and "secret" not in err


def test_silent_read_failures_are_logged_masked(tmp_path, monkeypatch):
    store = TaskStore(tmp_path)
    ctx = Context(tmp_path, store)

    # 1. pr_call / watch.ci caches the failure for 60s and logs masked failure.
    record = {"pull_request": {"number": 42}, "published_at": "2026-01-01T00:00:00Z", "state": "to_merge"}
    monkeypatch.setattr(task_remote_checks.git, "pr_checks", lambda *_a, **_kw: (_ for _ in ()).throw(
        FactoryError("gh_failed", f"gh fail {TOKEN_LIKE}", EXIT_ERROR)))
    board_watch.ci_cache.clear()
    assert board_watch.ci(ctx, "T-1", record)["status"] == "unreadable"
    assert board_watch.ci(ctx, "T-1", record)["status"] == "unreadable"  # cached 60s

    # 2. collect._quick_items on broken file.
    monkeypatch.setattr(quick_records, "read", lambda *_a, **_kw: (_ for _ in ()).throw(
        FactoryError("corrupt_quick", f"bad quick {TOKEN_LIKE}", EXIT_ERROR)))
    assert board_collect._quick_items(tmp_path) == []

    # 3. collect._sensitive on git error.
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(ctx, "base", lambda: "main")
    monkeypatch.setattr(board_collect, "_workspace_head", lambda *_a, **_kw: "abc")
    monkeypatch.setattr(board_collect.git, "pending_paths", lambda *_a, **_kw: (_ for _ in ()).throw(
        FactoryError("git_failed", f"bad git {TOKEN_LIKE}", EXIT_ERROR)))
    assert board_collect._sensitive("T-1", {"workspace": {"path": str(ws)}},
                                     {"approvals": {"categories": {"x": {}}}}, ctx, (1,)) == []

    # 4. limits.refresh broad except.
    monkeypatch.setattr(store, "read_task", lambda _tid: {"workspace": {"path": str(ws)}, "state": "running"})
    monkeypatch.setattr(limits, "_apply", lambda *_a, **_kw: (_ for _ in ()).throw(
        RuntimeError(f"limits fail {TOKEN_LIKE}")))
    errors: list[str] = []
    with capture_errors(lambda job, detail, **params: errors.append(f"{job} {detail}")):
        assert limits.refresh("T-1", ctx) is not None
    assert len(errors) == 1 and "limits fail" in errors[0]

    board_log = (tmp_path / "board.log").read_text(encoding="utf-8")
    assert TOKEN_LIKE not in board_log
    assert "gh fail" in board_log
    assert "bad quick" in board_log
    assert "bad git" in board_log


INTERNAL_NAMES = re.compile(r"\b(sync\.fetch|task_merges|task_remote_checks|record_\w+|board_merges|watch_merges|"
                            r"planning\.|close_approved|quick_records|limits\.refresh|pr_call)")


@pytest.mark.parametrize(("job", "params", "sentence"), [
    ("sync.fetch", {}, "Could not fetch from origin: boom"),
    ("task_merges.record_merges", {}, "Could not record the merged tasks: boom"),
    ("task_remote_checks.record_deploys", {}, "Could not check the deployments: boom"),
    ("planning.close_approved_designers", {}, "Could not close the designers of approved designs: boom"),
    ("board_merges.watch_merges", {}, "Could not watch for merges: boom"),
    ("refresh", {}, "Could not refresh the board: boom"),
    ("GET /api/design", {}, "The board could not load some details: boom"),
    ("POST /api/todo-task", {}, "A board action failed: boom"),
    ("quick_records.read", {}, "Could not read the quick changes: boom"),
    ("sensitive", {"task": "T-1"}, "Could not check the sensitive files of T-1: boom"),
    ("limits.refresh", {"task": "T-1"}, "Could not check the agent's usage limit for T-1: boom"),
    ("pr_call", {"n": 7}, "Could not read PR #7 from GitHub: boom"),
    ("ci", {"n": 7}, "Could not read the CI of PR #7: boom"),
])
def test_activity_says_plain_translatable_words(tmp_path, job, params, sentence):
    assert board_audit.log_failure(tmp_path, job, "boom", **params) is True
    assert board_audit.log_failure(tmp_path, job, "boom", **params) is False
    [entry] = store_pilot.read_log(tmp_path, limit=None)
    assert entry["text"] == sentence and entry["error"] == "boom"
    assert entry["msg"]["params"] == {**params, "detail": "boom"}
    assert entry["msg"]["key"].endswith("{detail}")
    assert not INTERNAL_NAMES.search(entry["text"])
    assert job in (tmp_path / "board.log").read_text(encoding="utf-8")


def test_a_job_without_its_own_sentence_is_still_logged(tmp_path):
    from swfactory.board import audit
    from swfactory.store import pilot as store_pilot

    assert audit.log_failure(tmp_path, "some.new_job", "boom")
    assert "some.new_job: boom" in (tmp_path / "board.log").read_text()
    entry = store_pilot.read_log(tmp_path)[-1]
    assert "boom" in entry["text"] and "some.new_job" not in entry["text"]
