"""What the board costs: git calls and YAML parses of a warm collect, when its reuse is dropped,
the stale-while-revalidate snapshot and the ETag."""

import gzip
import http.client
import json
import threading
import time
import urllib.parse
import urllib.request

import pytest
import yaml
from conftest import CHANGE, DESIGN, FOLDER
from test_board import board_task, collect, get, home, live, post, run_page  # noqa: F401

from swfactory.adapters import git as swgit
from swfactory.app import sync, task_catalog, task_context
from swfactory.board import cache
from swfactory.board import collect as board_collect
from swfactory.cli.dispatch import main
from swfactory.core import file_policy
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
def twenty(repo, fake_orca, home, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(repo.root)
    folder = repo.root / FOLDER
    folder.mkdir(parents=True)
    (folder / "design.md").write_text(twenty_tasks_design())
    assert main(["design", "approve", CHANGE, "--message", "approve CHG-0012"]) == 0
    capsys.readouterr()
    store = TaskStore(repo.root / ".factory" / "state")
    workspaces = {}
    for number, state in enumerate(STATES, 1):
        if state is None:
            continue
        task, name = f"{CHANGE}-{number:02}", f"w{number}"
        path = repo.add_worktree(name)
        commit = repo.commit(f"src/{name}.py", "x = 1\n", "work", cwd=path)
        workspaces[task] = path
        run, report = completed_review(repo, store, task, commit)
        reviewed = state in ("in_review", "to_merge")
        record = {**empty_state(task), "state": state, "workspace": {"orca_id": f"repo::{path}", "branch": name},
                  "attempts": [{"id": 1, "agent": "claude", "started_at": "2026-10-01T10:00:00Z"}],
                  "review_runs": [run] if reviewed else [], "reviews": [report] if reviewed else []}
        store.update_task(task, lambda _, record=record: record, "x")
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


# --- The snapshot the server serves ---------------------------------------------------------------


class Computing:
    def __init__(self):
        self.jobs, self.fail, self.value, self.threads = [], False, 0, []
        self.release = threading.Event()
        self.release.set()

    def __call__(self, jobs):
        self.jobs.append(jobs)
        self.threads.append(threading.current_thread())
        assert self.release.wait(10)
        if self.fail:
            raise RuntimeError("no git")
        return {"value": self.value, "generated_at": str(len(self.jobs))}


def settled(snapshot):
    snapshot.close()
    return snapshot.get()


def test_snapshot_serves_the_last_board_and_recomputes_behind_it():
    clock, compute = [0.0], Computing()
    snapshot = cache.Snapshot(compute, interval=2.0, clock=lambda: clock[0])
    body, etag = snapshot.get()
    assert (compute.jobs, json.loads(body)["value"]) == ([False], 0)  # the first, in the request, without jobs
    clock[0] = 1.0
    assert snapshot.get() == (body, etag) and len(compute.jobs) == 1  # still fresh
    clock[0], compute.value = 100.0, 1
    compute.release.clear()
    assert snapshot.get() == (body, etag)  # old: served at once
    assert snapshot.get() == (body, etag)  # and only one computation runs
    compute.release.set()
    snapshot.close()
    assert compute.jobs == [False, True] and compute.threads[1] is not threading.current_thread()
    assert json.loads(snapshot.get()[0])["value"] == 1
    time.sleep(0.05)
    assert len(compute.jobs) == 2  # no request, no computation: there is no loop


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


def test_server_answers_304_and_keeps_the_periodic_jobs_off_the_first_request(live, monkeypatch):  # noqa: F811
    url = live[0]
    fetched = []
    monkeypatch.setattr(sync, "fetch", lambda *_, **__: fetched.append(threading.current_thread().name))
    monkeypatch.setattr(cache, "CACHE_SECONDS", 60.0)
    with urllib.request.urlopen(url + "api/board", timeout=60) as reply:
        etag = reply.headers["ETag"]
        assert reply.headers["Cache-Control"] == "no-cache" and etag
    assert fetched == []
    request = urllib.request.Request(url + "api/board", headers={"If-None-Match": etag})
    with pytest.raises(urllib.error.HTTPError) as unchanged:
        urllib.request.urlopen(request, timeout=60)
    assert (unchanged.value.code, unchanged.value.read()) == (304, b"")
    assert post(url + "api/ideas/add", {"text": "faster"}, live[1])[0] == 200
    with urllib.request.urlopen(request, timeout=60) as reply:  # an action: the next poll sees it
        assert [i["text"] for i in json.loads(reply.read())["ideas"]] == ["faster"]
    assert len(fetched) == 1 and fetched[0] != threading.main_thread().name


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

    def die(_jobs):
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
    snapshot = cache.Snapshot(lambda jobs: next(boards), interval=2.0, clock=lambda: clock[0])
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

    def counted_catalog(ctx, sync=True):
        counts["catalog"] += 1
        return real_catalog(ctx, sync=sync)

    monkeypatch.setattr(runs, "list_runs", counted_list_runs)
    monkeypatch.setattr(locks, "landing_holder", counted_landing)
    monkeypatch.setattr(task_catalog, "catalog", counted_catalog)
    collect(repo, home)
    assert counts["list_runs"] == 1
    assert counts["landing"] == 1
    assert counts["catalog"] == 1


def test_the_etag_ignores_checked_at_and_as_of(tmp_path):
    def payload(checked_at, as_of, value):
        return {
            "generated_at": "t",
            "value": value,
            "usage": [{"provider": "claude", "as_of": as_of, "session": {"used_percent": 10}}],
            "tasks": [{"merge_wait": {"checked_at": checked_at, "error": None}}],
        }

    boards, clock = iter([payload("t1", "a1", 1), payload("t2", "a2", 1), payload("t2", "a2", 2)]), [0.0]
    snapshot = cache.Snapshot(lambda jobs: next(boards), interval=2.0, clock=lambda: clock[0])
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
