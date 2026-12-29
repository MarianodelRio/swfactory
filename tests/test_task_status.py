"""Tests for parallel remote checks in `app/task_status.py` (#600)."""

from __future__ import annotations

import threading
import time

from conftest import CHANGE

from swfactory.adapters import github
from swfactory.app import sync, task_context
from swfactory.app.task import merges as task_merges
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task import status as task_status
from swfactory.core import clock
from swfactory.store.state import TaskStore, empty_state


def _make_to_merge_tasks(repo, count: int) -> None:
    tasks_yaml = "\n".join(
        f"  - id: {CHANGE}-{i:02d}\n    title: Task {i}\n    acceptance:\n      - check {i}"
        for i in range(1, count + 1)
    )
    (repo.root / f".factory/changes/{CHANGE}/tasks.yaml").write_text(f"tasks:\n{tasks_yaml}\n", encoding="utf-8")
    store = TaskStore(repo.root / ".factory" / "state")
    for i in range(1, count + 1):
        tid = f"{CHANGE}-{i:02d}"
        store.update_task(tid, lambda s, tid=tid, i=i: {
            **(s or empty_state(tid)),
            "state": "to_merge",
            "workspace": {"path": str(repo.root), "branch": f"feat/{tid}"},
            "published_at": "2026-10-01T10:00:00Z",
            "commits": [f"abc{i}"],
            "pull_request": {"number": i, "url": f"https://example.test/pr/{i}"},
        }, "x")


def test_status_queries_to_merge_tasks_with_pool_of_3(project, monkeypatch):  # noqa: F811
    _make_to_merge_tasks(project, 6)
    ctx = task_context.Context(project.root, TaskStore(project.root / ".factory" / "state"))

    monkeypatch.setattr(sync, "refresh", lambda *_a, **_kw: [])
    monkeypatch.setattr(task_merges, "record_merges", lambda *_a, **_kw: [])
    monkeypatch.setattr(task_remote_checks, "record_deploys", lambda *_a, **_kw: [])
    monkeypatch.setattr(clock, "now", lambda: "2026-10-01T10:05:00Z")
    orig_task_config = task_context.task_config
    monkeypatch.setattr(
        task_context, "task_config",
        lambda _ctx: {**orig_task_config(_ctx),
                      "git": {**orig_task_config(_ctx)["git"], "code_scanning": "warn"}},
    )

    lock = threading.Lock()
    active = 0
    max_active = 0

    def fake_pr_checks(number, cwd, timeout=None):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return {"status": "passed", "failed": [], "pending": [f"c-{number}"] if number % 2 else []}

    def fake_scanning(number, base, cwd, timeout=None, head=None):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        new = [{"rule": "py/test", "path": f"f{number}.py", "line": number}] if number % 2 else []
        return {"status": "ok", "count": len(new), "new": new}

    monkeypatch.setattr(github, "pr_checks", fake_pr_checks)
    monkeypatch.setattr(github, "code_scanning_alerts", fake_scanning)

    if hasattr(task_status, "REMOTE_WORKERS"):
        monkeypatch.setattr(task_status, "REMOTE_WORKERS", 1)
        sequential, _ = task_status.status(ctx, full=True)
        assert max_active == 1

        active = 0
        max_active = 0
        monkeypatch.setattr(task_status, "REMOTE_WORKERS", 3)
        pooled, _ = task_status.status(ctx, full=True)
        assert 1 < max_active <= 3
        assert pooled == sequential
    else:
        task_status.status(ctx, full=True)
        assert 1 < max_active <= 3, f"expected pooled concurrency in (1, 3], got {max_active}"
