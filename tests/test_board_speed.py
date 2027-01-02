"""What the board costs: git calls and YAML parses of a warm collect, when its reuse is dropped,
the stale-while-revalidate snapshot and the ETag."""

import gzip
import http.client
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
import yaml
from conftest import CHANGE, DESIGN, FOLDER, build_once
from test_board import board_task, collect, get, home, live, post, run_page  # noqa: F401

from swfactory.adapters import git as swgit
from swfactory.app import sync, task_context
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import status as task_status
from swfactory.board import cache
from swfactory.board import collect as board_collect
from swfactory.cli.dispatch import main
from swfactory.core import file_policy, system
from swfactory.domain import design_model, verification
from swfactory.store import config, locks, runs
from swfactory.store.state import TaskStore, empty_state

STATES = ["in_progress"] * 6 + ["in_review"] * 4 + ["to_merge"] * 4 + ["done"] * 4 + [None] * 2
ACTIVE = 10


def twenty_tasks_design():
    head, tail = DESIGN.split("## Acceptance criteria\n")[0], DESIGN.split("## Risks")[1]
    ids = range(1, len(STATES) + 1)
    criteria = "".join(f"- AC-{n:02}: Given {n}, when it runs, then it works — verified by: test\n" for n in ids)
    blocks = "".join(f"- id: {CHANGE}-{n:02}\n  title: Task {n}\n  depends_on: []\n  complexity: normal\n"
                     f"  review: [quality]\n  acceptance:\n    AC-{n:02}: manual\n" for n in ids)
    return (f"{head}## Acceptance criteria\n{criteria}\n## Approach\nStore a rule.\n\n## Implementation notes\n"
            f"`src/`.\n\n## Tasks\n```yaml\n{blocks}```\n\n## Risks{tail}")


def completed_review(repo, store, task_id, commit):
    """A completed, passing run of the review for `commit`, and its report, as `task review` and
    `review-complete` record them."""
    ctx = task_context.Context(repo.root, store)
    task = task_catalog.catalog(ctx)[task_id]
    cfg = config.load_config(repo.root / ".factory" / "config.toml")
    digest = design_model.digest((repo.root / task["design"]).read_text(encoding="utf-8"))
    run = {"id": f"run-{task_id}", "type": "review", "status": "completed", "agent": "claude", "commit": commit,
           "design_digest": digest, "policy_digest": file_policy.digest(cfg),
           "verification_digest": verification.digest(verification.plan(task, cfg["checks"])),
           "task_definition": {key: task[key] for key in design_model.REQUIRED + design_model.OPTIONAL if key in task},
           "evidence": [f"git:{commit}"]}
    report = {"type": "review", "run_id": run["id"], "round": 1, "verdict": "pass", "commit": commit,
              "findings": []}
    return run, report


@pytest.fixture
def twenty(repo, fake_orca, home, monkeypatch, capsys, snapshots, tmp_path):  # noqa: F811
    def build():
        folder = repo.root / FOLDER
        folder.mkdir(parents=True)
        (folder / "design.md").write_text(twenty_tasks_design())
        assert main(["design", "approve", CHANGE, "--message", "approve CHG-0012"]) == 0
        capsys.readouterr()
        store = TaskStore(repo.root / ".factory" / "state")
        for number, state in enumerate(STATES, 1):
            if state is None:
                continue
            task, name = f"{CHANGE}-{number:02}", f"w{number}"
            path = repo.add_worktree(name)
            commit = repo.commit(f"src/{name}.py", "x = 1\n", "work", cwd=path)
            run, report = completed_review(repo, store, task, commit)
            reviewed = state in ("in_review", "to_merge")
            record = {**empty_state(task), "state": state, "workspace": {"orca_id": f"repo::{path}", "branch": name},
                      "attempts": [{"id": 1, "agent": "claude", "started_at": "2026-10-01T10:00:00Z"}],
                      "review_runs": [run] if reviewed else [], "reviews": [report] if reviewed else []}
            store.update_task(task, lambda _, record=record: record, "x")

    build_once(snapshots, "twenty-board", tmp_path, monkeypatch, repo.root, build)
    store = TaskStore(repo.root / ".factory" / "state")
    workspaces = {f"{CHANGE}-{number:02}": repo.root.parent / "worktrees" / f"w{number}"
                  for number, state in enumerate(STATES, 1) if state is not None}
    return repo, store, workspaces


@pytest.fixture
def counted(monkeypatch):
    """Counts of git calls and YAML parses."""
    counts = {"git": 0, "yaml": 0}
    run, load = swgit.run, yaml.load

    def git_run(*args, **kwargs):
        counts["git"] += 1
        return run(*args, **kwargs)

    def yaml_load(*args, **kwargs):
        counts["yaml"] += 1
        return load(*args, **kwargs)

    monkeypatch.setattr(swgit, "run", git_run)
    monkeypatch.setattr(yaml, "load", yaml_load)
    board_collect._rows.clear()
    task_catalog._catalog_cache.clear()
    design_model.load_yaml.cache_clear()
    return counts


def stable(data):
    return {**data, "generated_at": None,
            "tasks": [{**t, "minutes_since_checkpoint": None} for t in data["tasks"]]}


def test_a_warm_collect_is_the_same_and_much_cheaper(twenty, home, counted):  # noqa: F811
    repo = twenty[0]
    started = time.perf_counter()
    first = collect(repo, home)
    cold, cold_seconds = dict(counted), time.perf_counter() - started
    counted.update(git=0, yaml=0)
    started = time.perf_counter()
    second = collect(repo, home)
    print(f"cold {cold_seconds:.2f}s {cold}; warm {time.perf_counter() - started:.2f}s {counted}")
    assert stable(second) == stable(first)
    assert cold["yaml"] == 1  # one tasks.yaml, read by the catalog and by the changes
    assert counted["yaml"] == 0
    assert counted["git"] == 3  # one worktree_heads call for all active workspaces, the base tips and `origin/HEAD`
    assert counted["git"] * 4 <= cold["git"]


def review_status(repo, home, task):  # noqa: F811
    return next(t for t in collect(repo, home)["tasks"] if t["id"] == task)["review_status"]


def test_a_row_is_computed_again_when_its_inputs_change(twenty, home, counted, monkeypatch):  # noqa: F811
    repo, store, workspaces = twenty
    reviewed, finished, unreviewed = f"{CHANGE}-07", f"{CHANGE}-11", f"{CHANGE}-01"
    assert review_status(repo, home, reviewed) == {"review": "passed"}
    repo.commit("src/more.py", "y = 2\n", "more", cwd=workspaces[reviewed])  # the workspace's commit
    assert review_status(repo, home, reviewed) == {"review": "stale"}

    store.update_task(reviewed, lambda s: {**s, "state": "blocked", "blocked_reason": "a question"}, "x")  # its state
    row = next(t for t in collect(repo, home)["tasks"] if t["id"] == reviewed)
    assert (row["state"], row["reason"]) == ("blocked", "a question")

    assert review_status(repo, home, finished) == {"review": "passed"}
    assert review_status(repo, home, unreviewed) == {"review": "missing"}
    settings = repo.root / ".factory" / "config.toml"
    settings.write_text('[review]\nmode = "never"\n')  # the config
    assert review_status(repo, home, unreviewed) == {}
    counted["git"] = 0
    collect(repo, home)
    assert counted["git"] == 3
    settings.write_text('[review]\nmode = "always"\n')
    collect(repo, home)
    monkeypatch.setattr(board_collect, "ROW_SECONDS", 0.0)  # the cap
    counted["git"] = 0
    collect(repo, home)
    assert counted["git"] > ACTIVE + 1


def test_rows_computed_together_expire_at_different_refreshes(twenty, home, counted, monkeypatch):  # noqa: F811
    repo, _, _ = twenty
    clock = [1000.0]
    monkeypatch.setattr(board_collect.time, "monotonic", lambda: clock[0])
    collect(repo, home)  # every row is computed at the same moment
    per_refresh = []
    for _ in range(12):  # one refresh every 5 s for a minute
        clock[0] += 5
        counted["git"] = 0
        collect(repo, home)
        per_refresh.append(counted["git"] - 3)
    cold = sum(per_refresh)
    assert cold > 0 and max(per_refresh) < cold  # spread over several refreshes, not all in one
    offsets = [board_collect._row_age_offset(f"{CHANGE}-{n:02d}") for n in range(1, 21)]
    assert all(0 <= o < board_collect.ROW_SECONDS / 2 for o in offsets) and len(set(offsets)) > 10


# --- The snapshot the server serves ---------------------------------------------------------------


class Computing:
    def __init__(self):
        self.calls, self.fail, self.value, self.threads = 0, False, 0, []
        self.release = threading.Event()
        self.release.set()

    def __call__(self):
        self.calls += 1
        self.threads.append(threading.current_thread())
        assert self.release.wait(10)
        if self.fail:
            raise RuntimeError("no git")
        return {"value": self.value, "generated_at": str(self.calls)}


def settled(snapshot):
    snapshot.close()
    return snapshot.get()


def test_snapshot_serves_the_last_board_and_recomputes_behind_it():
    clock, compute = [0.0], Computing()
    snapshot = cache.Snapshot(compute, interval=2.0, clock=lambda: clock[0])
    body, etag = snapshot.get()
    assert (compute.calls, json.loads(body)["value"]) == (1, 0)  # the first, in the request
    clock[0] = 1.0
    assert snapshot.get() == (body, etag) and compute.calls == 1  # still fresh
    clock[0], compute.value = 100.0, 1
    compute.release.clear()
    assert snapshot.get() == (body, etag)  # old: served at once
    assert snapshot.get() == (body, etag)  # and only one computation runs
    compute.release.set()
    snapshot.close()
    assert compute.calls == 2 and compute.threads[1] is not threading.current_thread()
    assert json.loads(snapshot.get()[0])["value"] == 1
    time.sleep(0.05)
    assert compute.calls == 2  # no request, no computation: there is no loop


def test_snapshot_keeps_the_etag_while_only_the_time_changes_and_waits_after_an_action():
    clock, compute = [0.0], Computing()
    snapshot = cache.Snapshot(compute, interval=2.0, clock=lambda: clock[0])
    _, etag = snapshot.get()
    clock[0] = 3.0
    snapshot.get()
    body, again = settled(snapshot)
    assert (json.loads(body)["generated_at"], again) == ("2", etag)
    compute.value = 5
    snapshot.invalidate()
    body, changed = snapshot.get()
    assert json.loads(body)["value"] == 5 and changed != etag


def test_snapshot_keeps_the_last_good_board_and_reports_the_error():
    clock, compute = [0.0], Computing()
    compute.fail = True
    snapshot = cache.Snapshot(compute, interval=2.0, clock=lambda: clock[0])
    with pytest.raises(RuntimeError):
        snapshot.get()
    compute.fail = False
    _, etag = snapshot.get()  # nothing to serve yet: tried again
    compute.fail = True
    snapshot.invalidate()
    body, failed = snapshot.get()
    assert json.loads(body) == {"value": 0, "generated_at": "2", "refresh_error": "RuntimeError: no git"}
    assert failed != etag
    compute.fail = False
    snapshot.invalidate()
    assert "refresh_error" not in json.loads(snapshot.get()[0])


def test_server_answers_304_and_keeps_the_periodic_jobs_off_the_requests(live, monkeypatch):  # noqa: F811
    url = live[0]
    fetched = []
    monkeypatch.setattr(sync, "fetch", lambda *_, **__: fetched.append(threading.current_thread().name))
    monkeypatch.setattr(cache, "CACHE_SECONDS", 60.0)
    with urllib.request.urlopen(url + "api/board", timeout=60) as reply:
        etag = reply.headers["ETag"]
        assert reply.headers["Cache-Control"] == "no-cache" and etag
    request = urllib.request.Request(url + "api/board", headers={"If-None-Match": etag})
    with pytest.raises(urllib.error.HTTPError) as unchanged:
        urllib.request.urlopen(request, timeout=60)
    assert (unchanged.value.code, unchanged.value.read()) == (304, b"")
    assert post(url + "api/ideas/add", {"text": "faster"}, live[1])[0] == 200
    with urllib.request.urlopen(request, timeout=60) as reply:  # an action: the next poll sees it
        assert [i["text"] for i in json.loads(reply.read())["ideas"]] == ["faster"]
    deadline = time.monotonic() + 10
    while not fetched and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(fetched) == 1 and "_loop" in fetched[0]  # the jobs thread, once a minute


# --- The agents' folders --------------------------------------------------------------------------


def test_a_folder_is_listed_again_only_when_it_changes(tmp_path, monkeypatch):
    from swfactory.adapters.agents import codex as codex_adapter
    from swfactory.core import system

    day = tmp_path / "2026" / "10" / "01"
    day.mkdir(parents=True)
    first = day / "rollout-a.jsonl"
    first.write_text('{"payload": {"cwd": "/w"}}\n')
    scans = []
    scandir = system.os.scandir
    monkeypatch.setattr(system.os, "scandir", lambda path: scans.append(path) or scandir(path))
    assert codex_adapter.rollouts(tmp_path) == [first] and len(scans) == 4
    assert codex_adapter.rollouts(tmp_path) == [first] and len(scans) == 4
    assert codex_adapter.meta(first) == {"cwd": "/w"}
    time.sleep(0.05)  # past the file system's timestamp granularity
    second = day / "rollout-b.jsonl"
    second.write_text("not json\n")
    assert sorted(codex_adapter.rollouts(tmp_path)) == [first, second] and len(scans) == 5
    assert codex_adapter.meta(second) is None
    assert codex_adapter.rollouts(tmp_path / "missing") == []


def test_a_refresh_that_dies_does_not_wedge_the_snapshot(monkeypatch):
    monkeypatch.setattr(threading, "excepthook", lambda args: None)  # the dying thread is the point
    clock, compute = [0.0], Computing()
    snapshot = cache.Snapshot(compute, interval=2.0, clock=lambda: clock[0])
    body, _ = snapshot.get()
    clock[0] = 100.0

    def die():
        raise SystemExit  # not an Exception: the refresh thread ends without storing anything

    snapshot._compute = die
    snapshot.get()  # starts the refresh
    snapshot.close()
    snapshot.invalidate()  # an action: `get()` now waits for a refresh
    result: list[bytes] = []
    reader = threading.Thread(target=lambda: result.append(snapshot.get()[0]), daemon=True)
    reader.start()
    reader.join(5)
    assert not reader.is_alive() and result == [body]


def test_the_etag_ignores_what_the_page_never_prints_at_any_depth():
    def shown(minutes, last, value):
        return {"generated_at": "t", "value": value,
                "tasks": [{"minutes_since_checkpoint": minutes, "runs": [{"last_activity": last, "active": True}]}]}

    boards, clock = iter([shown(1, "a", 1), shown(2, "b", 1), shown(2, "b", 2)]), [0.0]
    snapshot = cache.Snapshot(lambda: next(boards), interval=2.0, clock=lambda: clock[0])
    _, first = snapshot.get()
    clock[0] = 3.0
    snapshot.get()
    _, same = settled(snapshot)
    clock[0] = 6.0
    snapshot.get()
    _, other = settled(snapshot)
    assert same == first and other != first


def test_collect_falls_back_to_git_head_when_workspace_is_missing_from_worktree_heads(
    twenty, home, monkeypatch,  # noqa: F811
):
    repo, _, workspaces = twenty
    board_collect._rows.clear()
    first = collect(repo, home)
    head_calls = []
    real_head = swgit.head
    monkeypatch.setattr(swgit, "worktree_heads", lambda cwd=None: {})
    monkeypatch.setattr(swgit, "head", lambda cwd: head_calls.append(cwd.resolve()) or real_head(cwd))
    second = collect(repo, home)
    assert stable(second) == stable(first)
    assert len(head_calls) == ACTIVE
    assert set(head_calls) == {workspaces[f"{CHANGE}-{n:02}"].resolve() for n, s in enumerate(STATES, 1)
                               if s in ("in_progress", "in_review")}


def test_sensitive_warm_collect_spawns_no_git_and_refreshes_on_index_or_ttl(twenty, home, monkeypatch):  # noqa: F811
    repo, _, workspaces = twenty
    settings = repo.root / ".factory" / "config.toml"
    settings.write_text('[approvals.categories.auth]\npaths = ["src/auth/**"]\n')
    board_collect._rows.clear()
    board_collect._sensitive_cache.clear()
    collect(repo, home)

    head_calls = []
    pending_calls = []
    real_head = swgit.head
    real_pending = swgit.pending_paths
    monkeypatch.setattr(swgit, "head", lambda cwd: head_calls.append(cwd) or real_head(cwd))
    monkeypatch.setattr(swgit, "pending_paths", lambda cwd: pending_calls.append(cwd) or real_pending(cwd))

    # Warm steady poll spawns zero git calls for sensitive paths
    collect(repo, home)
    assert head_calls == []
    assert pending_calls == []

    # Staging a sensitive file updates the worktree index mtime -> shows on the very next poll
    first_task = f"{CHANGE}-01"
    auth_dir = workspaces[first_task] / "src" / "auth"
    auth_dir.mkdir(parents=True, exist_ok=True)
    (auth_dir / "login.py").write_text("TOKEN = 1\n", encoding="utf-8")
    swgit.run(["add", "src/auth/login.py"], cwd=workspaces[first_task])
    data = collect(repo, home)
    row = next(t for t in data["tasks"] if t["id"] == first_task)
    assert row["sensitive"][0]["category"] == "auth"
    assert row["sensitive"][0]["files"] == ["src/auth/login.py"]

    # Unstaged edit without index change shows once TTL (~15s) expires
    second_task = f"{CHANGE}-02"
    auth_dir2 = workspaces[second_task] / "src" / "auth"
    auth_dir2.mkdir(parents=True, exist_ok=True)
    (auth_dir2 / "session.py").write_text("S = 1\n", encoding="utf-8")
    monkeypatch.setattr(board_collect, "SENSITIVE_SECONDS", 0.0)
    data2 = collect(repo, home)
    row2 = next(t for t in data2["tasks"] if t["id"] == second_task)
    assert row2["sensitive"][0]["category"] == "auth"
    assert row2["sensitive"][0]["files"] == ["src/auth/session.py"]


def test_collect_reads_runs_landing_and_catalog_once(twenty, home, monkeypatch):  # noqa: F811
    repo, _, _ = twenty
    board_collect._rows.clear()
    board_collect._sensitive_cache.clear()
    counts = {"list_runs": 0, "landing": 0, "catalog": 0}
    real_list_runs = runs.list_runs
    real_landing = locks.landing_holder
    real_catalog = task_catalog.catalog

    def counted_list_runs(*args, **kwargs):
        counts["list_runs"] += 1
        return real_list_runs(*args, **kwargs)

    def counted_landing(root):
        counts["landing"] += 1
        return real_landing(root)

    def counted_catalog(ctx, sync=True, **options):
        counts["catalog"] += 1
        return real_catalog(ctx, sync=sync, **options)

    monkeypatch.setattr(runs, "list_runs", counted_list_runs)
    monkeypatch.setattr(locks, "landing_holder", counted_landing)
    monkeypatch.setattr(task_catalog, "catalog", counted_catalog)
    collect(repo, home)
    assert counts["list_runs"] == 1
    assert counts["landing"] == 1
    assert counts["catalog"] == 1


@pytest.mark.integration
def test_the_etag_ignores_checked_at_and_as_of(tmp_path):
    def payload(checked_at, as_of, value):
        return {
            "generated_at": "t",
            "value": value,
            "usage": [{"provider": "claude", "as_of": as_of, "session": {"used_percent": 10}}],
            "tasks": [{"merge_wait": {"checked_at": checked_at, "error": None}}],
        }

    boards, clock = iter([payload("t1", "a1", 1), payload("t2", "a2", 1), payload("t2", "a2", 2)]), [0.0]
    snapshot = cache.Snapshot(lambda: next(boards), interval=2.0, clock=lambda: clock[0])
    _, first = snapshot.get()
    clock[0] = 3.0
    snapshot.get()
    _, same = settled(snapshot)
    clock[0] = 6.0
    snapshot.get()
    _, other = settled(snapshot)
    assert same == first and other != first

    run_page(tmp_path, """
const p1 = { usage: [{ provider: "claude", as_of: "t1" }], tasks: [{ merge_wait: { checked_at: "c1" } }] };
const p2 = { usage: [{ provider: "claude", as_of: "t2" }], tasks: [{ merge_wait: { checked_at: "c2" } }] };
if (semantic(p1) !== semantic(p2)) throw new Error("semantic should ignore checked_at and as_of");
""")


def test_server_serves_gzip_http11_304_and_closes_on_error(live):  # noqa: F811
    url = live[0]
    parsed = urllib.parse.urlparse(url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
    try:
        conn.request("GET", "/api/board", headers={"Accept-Encoding": "gzip"})
        resp = conn.getresponse()
        raw_gz = resp.read()
        assert resp.version == 11
        assert resp.status == 200
        assert resp.getheader("Content-Encoding") == "gzip"
        assert resp.getheader("Vary") == "Accept-Encoding"
        assert int(resp.getheader("Content-Length") or "0") == len(raw_gz)
        etag = resp.getheader("ETag")
        assert etag

        # Same keep-alive connection: 304 with If-None-Match
        conn.request("GET", "/api/board", headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
        resp304 = conn.getresponse()
        body304 = resp304.read()
        assert resp304.status == 304 and body304 == b""

        # Uncompressed request decodes to identical JSON
        conn.request("GET", "/api/board", headers={"Accept-Encoding": "identity"})
        resp_plain = conn.getresponse()
        raw_plain = resp_plain.read()
        assert resp_plain.status == 200
        assert resp_plain.getheader("Content-Encoding") is None
        assert json.loads(gzip.decompress(raw_gz)) == json.loads(raw_plain)

        # Error response includes Connection: close
        conn.request("GET", "/nonexistent")
        err_resp = conn.getresponse()
        err_resp.read()
        assert err_resp.status == 404
        assert err_resp.getheader("Connection") == "close"
    finally:
        conn.close()


def test_fresh_data_waits_for_an_old_board_while_polls_get_the_last_one():
    clock, compute = [0.0], Computing()
    snapshot = cache.Snapshot(compute, interval=2.0, clock=lambda: clock[0])
    body, etag = snapshot.get()
    assert snapshot.data(fresh=True)["value"] == 0  # fresh enough: no computation
    clock[0], compute.value = 100.0, 1
    compute.release.clear()
    got: list[dict] = []
    engine = threading.Thread(target=lambda: got.append(snapshot.data(fresh=True)))
    engine.start()
    time.sleep(0.05)
    assert not got  # the engine waits for the new board...
    assert snapshot.get() == (body, etag)  # ...while a poll gets the last one at once
    compute.release.set()
    engine.join(5)
    assert got and got[0]["value"] == 1
    snapshot.close()


@pytest.mark.integration
def test_the_etag_ignores_last_tick_at(tmp_path):
    def payload(tick_at, value):
        return {
            "generated_at": "t",
            "value": value,
            "pilot": {"mode": "copilot", "engine": {"running": True, "last_tick_at": tick_at}},
        }

    boards, clock = iter([payload("2026-10-01T10:00:00Z", 1), payload("2026-10-01T10:00:30Z", 1),
                          payload("2026-10-01T10:00:30Z", 2)]), [0.0]
    snapshot = cache.Snapshot(lambda: next(boards), interval=2.0, clock=lambda: clock[0])
    _, first = snapshot.get()
    clock[0] = 3.0
    snapshot.get()
    _, same = settled(snapshot)
    clock[0] = 6.0
    snapshot.get()
    _, other = settled(snapshot)
    assert same == first and other != first

    run_page(tmp_path, """
const p1 = { pilot: { mode: "copilot", engine: { running: true, last_tick_at: "2026-10-01T10:00:00Z" } } };
const p2 = { pilot: { mode: "copilot", engine: { running: true, last_tick_at: "2026-10-01T10:00:30Z" } } };
if (semantic(p1) !== semantic(p2)) throw new Error("semantic should ignore last_tick_at");
""")


def test_entered_at_is_cached_and_skipped_for_done_tasks(twenty, home, monkeypatch):  # noqa: F811
    from swfactory.app import why as app_why

    repo, store, _ = twenty
    done_task = f"{CHANGE}-15"  # done
    blocked_task = f"{CHANGE}-01"  # in_progress -> block it
    store.update_task(blocked_task, lambda s: {**s, "state": "blocked", "blocked_reason": "paused"}, "block")

    ev_opens: list[str] = []
    real_entered_at = TaskStore.entered_at
    real_path_open = Path.open

    def counted_open(self, *args, **kwargs):
        if self.name.endswith(".events.jsonl"):
            ev_opens.append(self.name)
        return real_path_open(self, *args, **kwargs)

    entered_calls: list[str] = []

    def counted_entered_at(self, task_id):
        entered_calls.append(task_id)
        return real_entered_at(self, task_id)

    monkeypatch.setattr(Path, "open", counted_open)
    monkeypatch.setattr(TaskStore, "entered_at", counted_entered_at)

    board_collect._rows.clear()
    collect(repo, home)
    assert done_task not in entered_calls
    assert blocked_task in entered_calls
    first_val = store.entered_at(blocked_task)
    assert first_val is not None

    ev_opens.clear()
    entered_calls.clear()
    collect(repo, home)
    assert done_task not in entered_calls
    assert ev_opens == []  # cached by (mtime, size)
    assert app_why.explain_task(
        task_catalog.catalog(task_context.Context(repo.root, store), sync=False)[done_task],
        store.read_task(done_task), task_context.Context(repo.root, store),
    )["code"] in ("done", "merged_cleanup")
    assert done_task not in entered_calls


def test_build_task_facts_memoizes_dependencies_per_snapshot(repo, fake_orca, home, monkeypatch, capsys):  # noqa: F811
    from swfactory.app import why as app_why

    monkeypatch.chdir(repo.root)
    folder = repo.root / FOLDER
    folder.mkdir(parents=True)
    head, tail = DESIGN.split("## Acceptance criteria\n")[0], DESIGN.split("## Risks")[1]
    # Diamond dependency: 1 -> (2, 3) -> 4 -> 5
    criteria = "".join(f"- AC-0{i}: Given {i}, when it runs, then it works — verified by: test\n"
                       for i in range(1, 6))
    deps = {1: [], 2: [f"{CHANGE}-01"], 3: [f"{CHANGE}-01"], 4: [f"{CHANGE}-02", f"{CHANGE}-03"], 5: [f"{CHANGE}-04"]}
    blocks = "".join(f"- id: {CHANGE}-0{i}\n  title: Task {i}\n  depends_on: {json.dumps(deps[i])}\n"
                     f"  complexity: normal\n  review: [quality]\n  acceptance:\n    AC-0{i}: manual\n"
                     for i in range(1, 6))
    (folder / "design.md").write_text(
        f"{head}## Acceptance criteria\n{criteria}\n## Approach\nRule.\n\n## Implementation notes\n`src/`.\n\n"
        f"## Tasks\n```yaml\n{blocks}```\n\n## Risks{tail}"
    )
    assert main(["design", "approve", CHANGE, "--message", f"approve {CHANGE}"]) == 0
    capsys.readouterr()

    built: list[str] = []
    real_build = app_why.build_task_facts

    def counted_build(task, *args, **kwargs):
        built.append(str(task["id"]))
        return real_build(task, *args, **kwargs)

    monkeypatch.setattr(app_why, "build_task_facts", counted_build)
    board_collect._rows.clear()
    collect(repo, home)
    # Without memoization, diamond 1 <- (2,3) <- 4 <- 5 builds 1 many times; with memoization, once per task.
    assert len(built) == 5 and len(set(built)) == 5


def test_watch_merges_reads_only_changed_waiting_records(twenty, home, monkeypatch):  # noqa: F811
    from swfactory.board import merges as board_merges

    repo, store, _ = twenty
    ctx = task_context.Context(repo.root, store)
    cat = task_catalog.catalog(ctx, sync=False)
    monkeypatch.setattr(board_merges, "check_merge", lambda c, tid: ({"merged": False}, []))
    board_merges._merge_checks.clear()
    board_merges.watch_merges(ctx, catalog=cat)

    reads: list[str] = []
    real_read_task = TaskStore.read_task

    def counted_read_task(self, task_id):
        reads.append(task_id)
        return real_read_task(self, task_id)

    monkeypatch.setattr(TaskStore, "read_task", counted_read_task)
    board_merges.watch_merges(ctx, catalog=cat)
    assert reads == []  # unchanged records are not re-read


def test_collect_skips_subagent_scan_for_done_tasks(twenty, home, monkeypatch):  # noqa: F811
    from swfactory.adapters import agents as agent_providers

    repo, store, workspaces = twenty
    done_ws = {str(workspaces[f"{CHANGE}-{n:02}"].resolve()) for n, s in enumerate(STATES, 1) if s == "done"}
    scanned: list[str] = []
    for provider in agent_providers.PROVIDERS:
        orig = provider.subagents

        def spy(home_dir, ws, roots=None, _orig=orig):
            scanned.append(str(ws.resolve()))
            return _orig(home_dir, ws, roots=roots)

        monkeypatch.setattr(provider, "subagents", spy)

    board_collect._rows.clear()
    collect(repo, home)
    assert not any(p in done_ws for p in scanned)


def test_fresh_data_after_an_action_waits_past_the_poll_timeout():
    """The Pilot engine never decides on an old board, however slow the refresh (a slow Windows runner)."""
    compute = Computing()
    snapshot = cache.Snapshot(compute, interval=2.0, wait_timeout=0.05)
    snapshot.get()
    compute.value = 1
    compute.release.clear()
    snapshot.invalidate()
    result: list[dict] = []
    reader = threading.Thread(target=lambda: result.append(snapshot.data(fresh=True)), daemon=True)
    reader.start()
    reader.join(0.3)  # six poll timeouts
    assert reader.is_alive() and not result
    compute.release.set()
    reader.join(5)
    assert result and result[0]["value"] == 1
    snapshot.close()


def test_snapshot_bounded_wait_when_refresh_hangs():
    clock, compute = [0.0], Computing()
    snapshot = cache.Snapshot(compute, interval=2.0, clock=lambda: clock[0], wait_timeout=0.05)
    body, etag = snapshot.get()
    assert json.loads(body)["value"] == 0

    compute.value = 1
    compute.release.clear()
    clock[0] = 10.0
    assert snapshot.get() == (body, etag)  # kicks off hung background refresh

    snapshot.invalidate()
    result: list[tuple[bytes, str]] = []
    reader = threading.Thread(target=lambda: result.append(snapshot.get()), daemon=True)
    reader.start()
    reader.join(0.5)
    assert not reader.is_alive()
    assert result == [(body, etag)]

    compute.release.set()
    snapshot.close()


def test_prune_clears_done_and_removed_tasks_from_caches_and_starts(twenty, home):  # noqa: F811
    from swfactory.board import merges as board_merges
    from swfactory.board import starts as board_starts
    from swfactory.board import watch as board_watch

    repo, store, _ = twenty
    root = str(store.root)
    done_id = f"{CHANGE}-15"
    removed_id = f"{CHANGE}-999"
    for tid in (done_id, removed_id):
        board_watch.ci_cache[(root, tid)] = (1.0, 1.0, {"status": "passed"})
        board_watch.scan_cache[(root, tid)] = (1.0, 1.0, None)
        board_merges._merge_checks[(root, tid)] = (1.0, "t", None)
        board_collect._sensitive_cache[(root, tid)] = ((), (), 1.0, [])
        board_starts._starts[(root, tid)] = {"failed": {"reason": "x", "at": "t"}}
    board_collect._rows[(root, removed_id)] = ((), 1.0, {})

    collect(repo, home)
    for tid in (done_id, removed_id):
        assert (root, tid) not in board_watch.ci_cache
        assert (root, tid) not in board_watch.scan_cache
        assert (root, tid) not in board_merges._merge_checks
        assert (root, tid) not in board_collect._sensitive_cache
        assert (root, tid) not in board_starts._starts
    assert (root, removed_id) not in board_collect._rows


def test_collect_runs_rev_parse_origin_main_once_when_rows_cleared(twenty, home, monkeypatch):  # noqa: F811
    repo, _, _ = twenty
    calls: list[tuple[tuple[str, ...], str | None]] = []
    real_run = swgit.run

    def spy_run(args, cwd=None, timeout=None):
        calls.append((tuple(args), str(cwd.resolve()) if cwd else None))
        return real_run(args, cwd, timeout)

    monkeypatch.setattr(swgit, "run", spy_run)
    board_collect._rows.clear()
    board_collect._sensitive_cache.clear()
    collect(repo, home)

    origin_checks = [
        args for args, _ in calls
        if args[:2] == ("rev-parse", "--verify") and any("origin/main" in a for a in args)
    ]
    assert len(origin_checks) == 1


def test_task_show_makes_no_duplicate_git_calls(twenty, monkeypatch, capsys):  # noqa: F811
    calls: list[tuple[tuple[str, ...], str | None]] = []
    real_run = swgit.run

    def spy_run(args, cwd=None, timeout=None):
        calls.append((tuple(args), str(cwd.resolve()) if cwd else None))
        return real_run(args, cwd, timeout)

    monkeypatch.setattr(swgit, "run", spy_run)
    assert main(["task", "show", f"{CHANGE}-07", "--json"]) == 0
    capsys.readouterr()
    assert len(calls) > 0
    dups = [call for call in set(calls) if calls.count(call) > 1]
    assert not dups, dups


def test_git_reading_scope_not_entered_around_sync_or_merge_recording(twenty, home, monkeypatch):  # noqa: F811
    from swfactory.adapters import git_cache
    from swfactory.app.task import merges as task_merges
    from swfactory.app.task import remote_checks as task_remote_checks
    from swfactory.app.task import status as task_status

    repo, store, _ = twenty
    ctx = task_context.Context(repo.root, store)
    observed_in_scope: list[tuple[str, bool]] = []

    for mod, name in (
        (sync, "refresh"),
        (task_merges, "record_merges"),
        (task_remote_checks, "record_deploys"),
    ):
        orig = getattr(mod, name)

        def spy(*args, _orig=orig, _name=name, **kwargs):
            observed_in_scope.append((_name, git_cache.active()))
            return _orig(*args, **kwargs)

        monkeypatch.setattr(mod, name, spy)

    task_status.status(ctx, full=True)
    main(["task", "show", f"{CHANGE}-07", "--full", "--json"])
    collect(repo, home)

    assert observed_in_scope
    assert all(not in_scope for _, in_scope in observed_in_scope), observed_in_scope


def test_board_log_rotates_at_size(tmp_path, monkeypatch):
    from swfactory.board import audit as board_audit

    log = tmp_path / "board.log"
    monkeypatch.setattr(board_audit, "LOG_MAX_BYTES", 200)
    for i in range(10):
        board_audit.log_action(log, "/api/tasks/todo", {"task": f"CHG-1.{i}"}, 200, None)
    backup = tmp_path / "board.log.1"
    assert backup.exists()
    assert log.stat().st_size < 200


@pytest.mark.integration
def test_page_bounds_per_task_maps(tmp_path):
    run_page(tmp_path, """
const tasks = [];
const changes = [];
for (let i = 0; i < 80; i++) {
  tasks.push({ id: `T-${i}`, change: `C-${i}`, title: `T ${i}`, state: "ready", column: "planning",
    card: mkCard("To do") });
  changes.push({ id: `C-${i}`, title: `C ${i}`, phase: "approved", tasks: [`T-${i}`], card: mkCard("To do") });
}
use({ repo: "demo", tasks, changes, counts: { planning: 0, development: 0 } });
for (let i = 0; i < 80; i++) {
  cacheSet(ui.tokens, `T-${i}`, { total: i });
  cacheSet(ui.timelines, `T-${i}`, { rounds: [] });
  cacheSet(ui.design, `C-${i}`, { markdown: "x" });
}
if (Object.keys(ui.tokens).length > UI_CACHE_LIMIT) throw new Error("tokens unbounded");
if (Object.keys(ui.timelines).length > UI_CACHE_LIMIT) throw new Error("timelines unbounded");
if (Object.keys(ui.design).length > UI_CACHE_LIMIT) throw new Error("design unbounded");
if (!ui.tokens["T-79"] || ui.tokens["T-0"]) throw new Error("expected LRU eviction of oldest");

// Removed task/change entries are pruned on next use()
use({ repo: "demo", tasks: [tasks[79]], changes: [changes[79]], counts: { planning: 0, development: 0 } });
if (Object.keys(ui.tokens).length !== 1 || !ui.tokens["T-79"]) throw new Error("expected removed tasks pruned");
if (Object.keys(ui.design).length !== 1 || !ui.design["C-79"]) throw new Error("expected removed changes pruned");
""")


def test_warm_collect_checks_each_wrapper_pid_once(twenty, home, monkeypatch):  # noqa: F811
    repo, store, workspaces = twenty
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        pids = [os.getpid(), os.getpid(), os.getpid(), child.pid, child.pid]
        starts = {os.getpid(): system.process_start(os.getpid()), child.pid: system.process_start(child.pid)}
        for number, pid in enumerate(pids, 1):
            task_id = f"{CHANGE}-{number:02}"
            run = runs.create(store.root, {"kind": "task", "id": task_id}, "lead", "claude", "hi",
                              str(workspaces[task_id]), task_id)
            runs.update(store.root, run["id"], lambda r, p=pid, s=starts[pid]: r.update(
                status="running", wrapper={"pid": p, "start": s},
            ))
            store.update_task(task_id, lambda rec, rid=run["id"]: {
                **rec, "attempts": [{**rec["attempts"][0], "run": rid}],
            }, "link run")

        board_collect._rows.clear()
        collect(repo, home)  # warm caches

        calls: list[int] = []
        for probe in ("_linux_process_start", "_windows_process_start", "_ps_process_start"):
            real = getattr(system, probe)
            monkeypatch.setattr(system, probe, lambda pid, real=real: calls.append(pid) or real(pid))

        collect(repo, home)
        assert len(calls) == 2
        assert set(calls) == {os.getpid(), child.pid}

        # Memo is per-refresh only, never shared across collects
        collect(repo, home)
        assert len(calls) == 4
    finally:
        child.terminate()
        child.wait(timeout=5)


def test_row_age_offset_applies_only_on_first_compute(twenty, home, monkeypatch):  # noqa: F811
    repo, _, _ = twenty
    board_collect._rows.clear()
    clock = [1000.0]
    monkeypatch.setattr(board_collect.time, "monotonic", lambda: clock[0])

    seen: dict[str, list[float]] = {}
    real_task_row = task_status.task_row

    def counted_task_row(task, *args, **kwargs):
        seen.setdefault(task["id"], []).append(clock[0])
        return real_task_row(task, *args, **kwargs)

    monkeypatch.setattr(task_status, "task_row", counted_task_row)
    collect(repo, home)
    for _ in range(60):  # 5 minutes, 5 s at a time
        clock[0] += 5.0
        collect(repo, home)

    checked = 0
    for number, state in enumerate(STATES, 1):
        if state is None:
            continue
        task_id = f"{CHANGE}-{number:02}"
        times = seen[task_id]
        assert len(times) >= 4
        checked += 1
        for prev, curr in zip(times[1:], times[2:], strict=False):
            assert curr - prev >= board_collect.ROW_SECONDS, (
                f"{task_id} recomputed after {curr - prev}s (< {board_collect.ROW_SECONDS}s): {times}"
            )
    assert checked == sum(1 for s in STATES if s is not None)


def test_sensitive_cache_entries_computed_together_expire_across_polls(twenty, home, monkeypatch):  # noqa: F811
    repo, _, _ = twenty
    settings = repo.root / ".factory" / "config.toml"
    settings.write_text('[approvals.categories.auth]\npaths = ["src/auth/**"]\n')
    board_collect._rows.clear()
    board_collect._sensitive_cache.clear()
    clock = [1000.0]
    monkeypatch.setattr(board_collect.time, "monotonic", lambda: clock[0])

    pending_calls: list[Path] = []
    real_pending = swgit.pending_paths
    monkeypatch.setattr(swgit, "pending_paths", lambda cwd: pending_calls.append(cwd) or real_pending(cwd))

    collect(repo, home)  # initializes all active tasks' sensitive cache together
    assert len(pending_calls) == ACTIVE

    per_poll: list[int] = []
    for _ in range(5):  # 15 s total, 3 s per poll
        clock[0] += 3.0
        pending_calls.clear()
        collect(repo, home)
        per_poll.append(len(pending_calls))

    assert sum(per_poll) == ACTIVE
    assert max(per_poll) < sum(per_poll), f"all sensitive entries expired in one poll: {per_poll}"


def test_warm_collect_caches_task_reads_unstarted_rows_limits_and_installed(twenty, home, monkeypatch):  # noqa: F811
    repo, store, _ = twenty
    board_collect._rows.clear()
    board_collect._installed_cache = None
    clock = [1000.0]
    monkeypatch.setattr(board_collect.time, "monotonic", lambda: clock[0])

    reads, row_calls, limit_calls, installed_calls = [], [], [], []
    real_read_text = system.read_text
    real_task_row = task_status.task_row
    from swfactory.app.agents import limits
    from swfactory.app.init import trust
    real_refresh = limits.refresh
    real_installed = trust.installed

    monkeypatch.setattr(system, "read_text",
                        lambda p: (reads.append(p) if p.parent == store.root and p.name.startswith(CHANGE) else None)
                        or real_read_text(p))
    monkeypatch.setattr(task_status, "task_row",
                        lambda *a, **kw: row_calls.append(a[0]["id"]) or real_task_row(*a, **kw))
    monkeypatch.setattr(limits, "refresh", lambda tid, *a, **kw: limit_calls.append(tid) or real_refresh(tid, *a, **kw))
    monkeypatch.setattr(trust, "installed", lambda a: installed_calls.append(a) or real_installed(a))

    first = collect(repo, home)
    assert len(limit_calls) == ACTIVE  # only WORKING/limited tasks, not done/to_merge/unstarted
    assert installed_calls  # populated on cold collect

    for lst in (reads, row_calls, limit_calls, installed_calls):
        lst.clear()
    clock[0] += 2.0
    second = collect(repo, home)
    assert stable(second) == stable(first)
    assert reads == []  # TaskStore.read_task stamp-cached
    assert row_calls == []  # unstarted (record is None) rows cached too
    assert len(limit_calls) == ACTIVE
    assert installed_calls == []  # trust.installed cached within 60s TTL

    clock[0] += 61.0
    collect(repo, home)
    assert installed_calls  # refreshed after 60s TTL

    # Updating a task invalidates read_task cache immediately
    store.update_task(f"{CHANGE}-01", lambda s: {**s, "blocked_reason": "check"}, "x")
    assert store.read_task(f"{CHANGE}-01")["blocked_reason"] == "check"

