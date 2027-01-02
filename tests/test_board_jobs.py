"""The board's GitHub and fetch work runs in its own thread, never inside a poll (#540)."""

from __future__ import annotations

import json
import threading
import time

import pytest
from conftest import TASK
from test_board import get, home, live, post, working  # noqa: F401 (fixtures)
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_publish import done as finished  # noqa: F401

from swfactory.adapters import github
from swfactory.app import sync, task_context
from swfactory.app.design import planning
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import merges as task_merges
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.board import cache as board_cache
from swfactory.board import collect as board_collect
from swfactory.board import jobs as jobs_mod
from swfactory.board import merges as board_merges
from swfactory.board import pilot as board_pilot
from swfactory.board import server as board_server
from swfactory.board import watch
from swfactory.board.jobs import Jobs
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore, empty_state

PASSED = {"status": "passed", "failed": [], "pending": []}


@pytest.fixture(autouse=True)
def forget_answers():
    for cache in (watch.ci_cache, watch.scan_cache, board_merges._merge_checks, board_merges._merge_error_codes):
        cache.clear()


class GitHub:
    """A fake GitHub that counts what it is asked and answers only while `open` is set."""

    def __init__(self, monkeypatch):
        self.asked: list[str] = []
        self.open = threading.Event()
        self.open.set()
        monkeypatch.setattr(github, "pr_state", lambda number, cwd: self._answer("pr", {"state": "OPEN"}))
        monkeypatch.setattr(task_remote_checks, "ci_status", lambda record, ctx: self._answer("ci", PASSED))
        monkeypatch.setattr(task_remote_checks, "code_scanning_status",
                            lambda record, ctx: self._answer("scan", None))
        monkeypatch.setattr(sync, "fetch", lambda *_a, **_kw: [])
        monkeypatch.setattr(task_merges, "_merged", lambda *_a: None)  # its branch has nothing of its own

    def _answer(self, what, answer):
        self.asked.append(what)
        assert self.open.wait(30)
        return answer


def to_merge(root, **fields):
    store = TaskStore(root / ".factory" / "state")
    store.update_task(TASK, lambda s: {
        **(s or empty_state(TASK)), "state": "to_merge", "published_at": "2026-10-01T10:00:00Z",
        "pull_request": {"number": 7, "url": "https://example.test/pr/7"}, **fields}, "x")
    return store


def row(board):
    return next(t for t in board["tasks"] if t["id"] == TASK)


def until(found, seconds=20.0):
    deadline = time.monotonic() + seconds
    while not (result := found()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
    return result


def test_an_action_shows_at_once_while_github_is_slow(project, live, monkeypatch):  # noqa: F811
    github = GitHub(monkeypatch)
    github.open.clear()
    to_merge(project.root, workspace={"path": str(project.add_worktree("w-slow")), "branch": "w-slow"})
    url, token, _ = live
    try:
        get(url + "api/board")  # the first board: GitHub is asked behind it, and never answers
        until(lambda: github.asked)
        status, body = post(url + board_server.ADD_IDEA[1:], {"text": "quick"}, token)
        assert status == 200, body
        started = time.monotonic()
        board = json.loads(get(url + "api/board")[1])
        seconds = time.monotonic() - started
        assert [i["text"] for i in board["ideas"]] == ["quick"]
        assert not github.open.is_set()
        print(f"action -> fresh board: {seconds:.3f}s")
        assert seconds < 1
    finally:
        github.open.set()


def test_github_is_asked_by_the_jobs_and_never_by_the_board(working, home, monkeypatch):  # noqa: F811
    github = GitHub(monkeypatch)
    to_merge(working.root)
    ctx = task_context.Context(working.root, TaskStore(working.root / ".factory" / "state"))
    first = row(board_collect.collect(ctx, home, fetch_remote=False))
    assert github.asked == [] and first["ci"] is None

    changes = []
    jobs = Jobs(working.root, ctx.store.root, lambda: changes.append(1))
    jobs.run_due()
    assert sorted(github.asked) == ["ci", "pr", "scan"] and changes == [1]
    assert row(board_collect.collect(ctx, home, fetch_remote=False))["ci"] == PASSED


def test_an_answer_lasts_until_the_commit_or_publication_changes(working, home, monkeypatch):  # noqa: F811
    github = GitHub(monkeypatch)
    store = to_merge(working.root)
    ctx = task_context.Context(working.root, store)
    Jobs(working.root, store.root).run_due()
    github.asked.clear()

    store.update_task(TASK, lambda s: {**s}, "x")
    assert row(board_collect.collect(ctx, home, fetch_remote=False))["ci"] == PASSED
    stale = time.monotonic() - watch.CI_SECONDS - 1
    key = (str(store.root), TASK)
    watch.ci_cache[key] = (watch.ci_cache[key][0], stale, PASSED)
    assert row(board_collect.collect(ctx, home, fetch_remote=False))["ci"] == PASSED  # until replaced
    assert github.asked == []

    store.update_task(TASK, lambda s: {**s, "commits": [*(s.get("commits") or []), "abc"]}, "x")
    assert row(board_collect.collect(ctx, home, fetch_remote=False))["ci"] is None


def test_jobs_run_once_at_a_time_and_say_nothing_when_nothing_is_due(working, monkeypatch):  # noqa: F811
    github = GitHub(monkeypatch)
    store = to_merge(working.root)
    changes = []
    jobs = Jobs(working.root, store.root, lambda: changes.append(1))
    github.open.clear()
    threads = [threading.Thread(target=jobs.run_due, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    until(lambda: github.asked)
    github.open.set()
    for thread in threads:
        thread.join(30)
    assert sorted(github.asked) == ["ci", "pr", "scan"]
    assert changes == [1]
    jobs.run_due()
    assert changes == [1]


def test_the_pilot_runs_the_due_jobs_before_it_decides(working, monkeypatch):  # noqa: F811
    state = working.root / ".factory" / "state"
    store_pilot.update(state, lambda s: {**s, "mode": "autopilot"})
    order = []
    jobs = Jobs(working.root, state)
    monkeypatch.setattr(jobs, "run_due", lambda: order.append("jobs"))
    snapshot = board_cache.Snapshot(lambda: order.append("board") or {"tasks": []})
    engine = board_pilot.PilotEngine(working.root, state, snapshot, threading.Lock(), threading.Event(), jobs)
    monkeypatch.setattr(board_pilot.domain_pilot, "decide",
                        lambda *_a: order.append("decide") or {"action": "none", "reason": "idle", "clear": []})
    monkeypatch.setattr(engine, "_apply_stale_cleanup", lambda _d: None)
    monkeypatch.setattr(engine, "_maybe_log_waiting", lambda *_a: None)
    engine.tick()
    assert order.index("jobs") < order.index("decide") and order[order.index("decide") - 1] == "board"
    snapshot.close()


@pytest.mark.parametrize("module", [watch, board_merges])
def test_prune_copes_with_answers_arriving_meanwhile(module):
    caches = [watch.ci_cache, watch.scan_cache] if module is watch else [board_merges._merge_checks]
    stop = threading.Event()
    started = threading.Event()

    def insert():
        n = 0
        while not stop.is_set():
            for cache in caches:
                cache[("root", f"T-{n}")] = (None, 0.0, None)
            n += 1
            if n == 50:
                started.set()
            if n % 2000 == 0:
                for cache in caches:
                    cache.clear()

    thread = threading.Thread(target=insert, daemon=True)
    thread.start()
    try:
        assert started.wait(timeout=5)
        for _ in range(200):
            module.prune("root", set())
    finally:
        stop.set()
        thread.join(10)
        for cache in caches:
            cache.clear()


def test_a_poke_runs_only_when_a_job_is_due_or_a_task_changed(working, monkeypatch):  # noqa: F811
    """Idle polls must not re-read every task; a due check or a task change still runs the jobs."""
    github = GitHub(monkeypatch)
    now = {"t": 10_000.0}
    monkeypatch.setattr(jobs_mod.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(board_merges.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(watch.time, "monotonic", lambda: now["t"])
    store = to_merge(working.root)
    catalogs: list[int] = []
    real_catalog = task_catalog.catalog

    def counting(ctx, sync=True, *, errors=None):  # noqa: A002
        catalogs.append(1)
        return real_catalog(ctx, sync=sync, errors=errors)

    jobs = Jobs(working.root, store.root)
    jobs.run_due()
    assert "pr" in github.asked
    github.asked.clear()
    monkeypatch.setattr(task_catalog, "catalog", counting)

    looks: list[int] = []
    ran: list[int] = []
    real_needs, real_run = jobs._needs_run, jobs.run_due

    def counted_needs() -> bool:
        looks.append(1)
        return real_needs()

    def counted_run() -> None:
        real_run()
        ran.append(1)

    monkeypatch.setattr(jobs, "_needs_run", counted_needs)
    monkeypatch.setattr(jobs, "run_due", counted_run)
    jobs.start()
    try:
        jobs.poke()  # the thread wakes and skips the run
        until(lambda: looks)
        assert catalogs == [] and ran == []

        now["t"] += board_merges.MERGE_WAIT_SECONDS  # merge watch only; CI and the origin fetch wait
        assert jobs._needs_run()
        jobs.poke()
        until(lambda: ran)
        assert "pr" in github.asked and "ci" not in github.asked and catalogs == [1]

        github.asked.clear()
        catalogs.clear()
        store.update_task(TASK, lambda s: {**s, "memory": "touched"}, "x")
        assert jobs._needs_run() and github.asked == []
        before = len(ran)
        jobs.poke()
        until(lambda: len(ran) > before)
        assert catalogs == [1]

        # No pull-request number: the fast merge watch is idle. Shorten CI so it comes due
        # while the origin fetch (MERGES_SECONDS) is still ahead.
        monkeypatch.setattr(watch, "CI_SECONDS", 5.0)
        store.update_task(TASK, lambda s: {**s, "pull_request": {"url": "https://example.test/pr/7"}}, "x")
        before = len(ran)
        jobs.poke()
        until(lambda: len(ran) > before)
        with jobs._gate:
            ci_due = jobs._next_ci
            assert jobs._next_watch == float("inf") and ci_due < jobs._next_merges
        now["t"] = ci_due
        assert jobs._needs_run()
        github.asked.clear()
        catalogs.clear()
        before = len(ran)
        jobs.poke()
        until(lambda: len(ran) > before)
        assert "ci" in github.asked and "pr" not in github.asked and catalogs == [1]
    finally:
        jobs.close()


def test_a_task_written_while_ci_is_in_flight_is_not_treated_as_seen(working, monkeypatch):  # noqa: F811
    """Due times come from the tasks read before CI. A file written while GitHub is in flight
    must stay unseen, or the next poke skips it until the minute timer."""
    GitHub(monkeypatch)
    store = to_merge(working.root)
    jobs = Jobs(working.root, store.root)
    real_fetch = watch.fetch_ci

    def fetch_and_publish(ctx, records):
        count = real_fetch(ctx, records)
        store.update_task(TASK, lambda s: {**s, "commits": ["abc123"]}, "x")
        return count

    monkeypatch.setattr(watch, "fetch_ci", fetch_and_publish)
    jobs.run_due()
    assert jobs._seen != jobs._task_stamp()
    assert jobs._needs_run()


def test_close_wakes_a_jobs_thread_that_has_nothing_due(working, monkeypatch):  # noqa: F811
    GitHub(monkeypatch)
    store = to_merge(working.root)
    catalogs: list[int] = []
    jobs = Jobs(working.root, store.root)
    jobs.run_due()
    monkeypatch.setattr(task_catalog, "catalog", lambda *args, **kwargs: catalogs.append(1) or {})
    jobs.start()
    jobs.poke()
    time.sleep(0.2)
    assert catalogs == []  # the thread woke, looked, and did not re-read the tasks
    started = time.monotonic()
    jobs.close(timeout=2)
    assert time.monotonic() - started < 1.5
    assert jobs._thread is not None and not jobs._thread.is_alive()


def test_close_returns_while_a_job_is_stuck(working, monkeypatch):  # noqa: F811
    github = GitHub(monkeypatch)
    github.open.clear()
    store = to_merge(working.root)
    jobs = Jobs(working.root, store.root)
    jobs.start()
    jobs.poke()
    until(lambda: github.asked)
    try:
        jobs.close(timeout=0.2)
    finally:
        github.open.set()


def test_a_watched_pull_request_is_not_asked_twice(working, monkeypatch):  # noqa: F811
    github = GitHub(monkeypatch)
    monkeypatch.setattr(task_remote_checks, "record_deploys", lambda _ctx: [])
    monkeypatch.setattr(planning, "close_approved_designers", lambda _ctx: None)
    store = to_merge(working.root)
    Jobs(working.root, store.root).run_due()
    assert github.asked.count("pr") == 1


@pytest.mark.parametrize("answer", [{"state": "OPEN"}, None])
def test_a_commit_already_in_the_base_records_the_merge_without_asking(finished, monkeypatch, answer):  # noqa: F811
    def pr_state(number, cwd):
        raise AssertionError("asked again")

    repo, store = finished["repo"], finished["store"]
    ctx = task_context.Context(repo.root, store)
    store.update_task(TASK, lambda s: {
        **(s or empty_state(TASK)), "state": "to_merge", "pull_request": {"number": 7, "url": "u"}}, "x")
    monkeypatch.setattr(github, "pr_state", pr_state)
    monkeypatch.setattr(task_merges, "_merged", lambda *_a: "2026-10-02T09:00:00Z" if answer else None)
    task_merges.record_merges(ctx, watched={TASK})
    assert store.read_task(TASK)["state"] == ("done" if answer else "to_merge")


def test_a_closed_or_unrecorded_pull_request_is_still_asked(working, monkeypatch):  # noqa: F811
    github = GitHub(monkeypatch)
    store = to_merge(working.root, pull_request={"number": 7, "url": "u", "closed": True})
    ctx = task_context.Context(working.root, store)
    task_merges.record_merges(ctx, watched={TASK})
    store.update_task(TASK, lambda s: {**s, "state": "done", "merged_at": None,
                                       "pull_request": {**s["pull_request"], "closed": False}}, "x")
    task_merges.record_merges(ctx, watched={TASK})
    assert github.asked == ["pr", "pr"]


def test_identical_answers_do_not_invalidate_again(working, monkeypatch):  # noqa: F811
    github = GitHub(monkeypatch)
    store = to_merge(working.root)
    changes = []
    jobs = Jobs(working.root, store.root, lambda: changes.append(1))
    jobs.run_due()
    assert changes == [1]

    github.asked.clear()
    monkeypatch.setattr(watch, "CI_SECONDS", 0.0)
    monkeypatch.setattr(board_merges, "MERGE_WAIT_SECONDS", 0.0)
    jobs._merges_at = float("-inf")
    jobs.run_due()
    assert sorted(github.asked) == ["ci", "pr", "scan"]
    assert changes == [1]


def test_changed_answer_invalidates_again(working, monkeypatch):  # noqa: F811
    from swfactory.core.output import FactoryError

    fake = GitHub(monkeypatch)
    store = to_merge(working.root)
    changes = []
    jobs = Jobs(working.root, store.root, lambda: changes.append(1))
    jobs.run_due()
    assert changes == [1]

    monkeypatch.setattr(watch, "CI_SECONDS", 0.0)
    monkeypatch.setattr(board_merges, "MERGE_WAIT_SECONDS", 0.0)
    jobs._merges_at = float("-inf")
    monkeypatch.setattr(
        task_remote_checks, "ci_status",
        lambda record, ctx: fake._answer("ci", {"status": "failed", "failed": ["unit"], "pending": []}),
    )
    jobs.run_due()
    assert changes == [1, 1]

    def failing_pr(number, cwd):
        fake._answer("pr", None)
        raise FactoryError("gh_failed", "boom")

    monkeypatch.setattr(github, "pr_state", failing_pr)
    jobs._merges_at = float("-inf")
    jobs.run_due()
    assert changes == [1, 1, 1]

    jobs._merges_at = float("-inf")
    jobs.run_due()
    assert changes == [1, 1, 1]

    monkeypatch.setattr(task_merges, "_merged", lambda *_a: "2026-10-02T09:00:00Z")
    jobs._merges_at = float("-inf")
    jobs.run_due()
    assert store.read_task(TASK)["state"] == "done"
    assert changes == [1, 1, 1, 1]

    monkeypatch.setattr(task_merges, "_merged", lambda *_a: "2026-10-02T09:00:00Z")
    jobs._merges_at = float("-inf")
    jobs.run_due()
    assert store.read_task(TASK)["state"] == "done"
    assert changes == [1, 1, 1, 1]
