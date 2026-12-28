"""How a finished task reaches the base branch: a PR the person merges, or a merge right away;
the branch is on the remote from the claim, and the workspace can be removed once merged."""

import json

import pytest
import yaml
from conftest import FOLDER, TASK, cli, git
from test_claim_launch import BRANCH, orca_calls
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_publish import done as finished  # noqa: F401
from test_publish import remote_branches

from swfactory.app import landing, task_cleanup, task_merges, task_publish
from swfactory.cli.spec import task_context


@pytest.fixture(autouse=True)
def no_ci_grace(monkeypatch):
    """These PRs have no checks on purpose: no wait for checks to register (test_publish_ci covers it)."""
    monkeypatch.setattr(landing, "CI_GRACE_SECONDS", 0)


def set_git(repo, **values):
    path = repo.root / ".factory/config.toml"
    lines = "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items())
    path.write_text(path.read_text() + "[git]\n" + lines)


def set_task_field(repo, **fields):
    path = repo.root / FOLDER / "tasks.yaml"
    data = yaml.safe_load(path.read_text())
    data["tasks"][0].update(fields)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def publish_merge(wait_ci=0):
    """What the engine does to merge (Autopilot, or `task merge`), shaped like a `cli` answer."""
    data, warnings = task_publish.publish(TASK, task_context(), wait_ci, merge=True)
    return 0, {"data": data, "warnings": warnings}


def test_the_branch_is_on_the_remote_from_the_claim(ready_to_finish, capsys):  # noqa: F811
    assert BRANCH in remote_branches(ready_to_finish["repo"])


def test_finish_backs_up_the_branch(finished):  # noqa: F811
    repo = finished["repo"]
    pushed = git("ls-remote", "origin", f"refs/heads/{BRANCH}", cwd=repo.root).split()[0]
    assert pushed == git("rev-parse", "HEAD", cwd=finished["workspace"])


def test_publish_leaves_the_merge_to_the_person(finished, fake_gh, fake_orca, capsys):  # noqa: F811
    code, out = cli(capsys, "task", "publish", TASK)
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (False, "to_merge")
    assert fake_gh.prs()[0].get("state", "OPEN") == "OPEN"
    linked = [c for c in orca_calls(fake_orca, "worktree set") if "--pr" in c]
    assert linked and linked[-1][linked[-1].index("--pr") + 1] == "1"


def test_a_merge_tidies_the_remote(finished, fake_gh, capsys):  # noqa: F811
    repo, store = finished["repo"], finished["store"]
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert fake_gh.prs()[0]["method"] == "--merge"
    record = store.read_task(TASK)
    assert (record["state"], record["merged_at"]) == ("done", "2026-10-20T12:00:00Z")
    assert remote_branches(repo) == ["main"]  # the merged branch is deleted on the remote


def test_a_merge_github_refuses_leaves_the_pr_open(finished, fake_gh, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup=False)
    publish_merge()  # opens PR #1 and merges it
    finished["store"].update_task(TASK, lambda s: {**s, "state": "to_merge"}, "x")
    fake_gh.set_pr(1, state="OPEN", unmergeable=True)
    code, out = publish_merge()
    assert code == 0, out
    assert out["data"]["state"] == "to_merge"
    assert any("could not be merged" in w for w in out["warnings"])


def test_a_merge_without_gh_leaves_it_to_the_person(finished, fake_gh, capsys):  # noqa: F811
    fake_gh.fail()
    code, out = publish_merge()
    assert code == 0, out
    assert out["data"]["state"] == "to_merge"
    assert any("cannot be merged into main" in w for w in out["warnings"])


def merge(finished, capsys):  # noqa: F811
    repo, store = finished["repo"], finished["store"]
    git("merge", "-q", "--no-ff", "-m", "merge", store.read_task(TASK)["workspace"]["branch"], cwd=repo.root)
    code, out = cli(capsys, "status")
    assert code == 0, out
    return next(t for t in out["data"]["tasks"] if t["id"] == TASK), out["data"]


def test_cleanup_is_offered_then_done(finished, capsys):  # noqa: F811
    from launcher_support import set_liveness

    from swfactory.store import runs

    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run["id"], lambda r: r.update(agent_state="idle", last_event_at=runs.now()))
    set_liveness(state, run["id"], "alive")  # kept during the 10-min quiet window
    task, _ = merge(finished, capsys)
    assert task["next_step"].startswith("merged: cleanup pending")
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert code == 0, out
    assert out["data"]["workspace_removed"] is True
    assert not finished["workspace"].exists()
    assert git("branch", "--list", BRANCH, cwd=finished["repo"].root) == ""
    assert merge_status(capsys)["next_step"] == "nothing: merged into main"


def merge_status(capsys):
    return next(t for t in cli(capsys, "status")[1]["data"]["tasks"] if t["id"] == TASK)


def test_cleanup_can_be_declined(finished, capsys):  # noqa: F811
    from launcher_support import set_liveness

    from swfactory.store import runs

    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run["id"], lambda r: r.update(agent_state="idle", last_event_at=runs.now()))
    set_liveness(state, run["id"], "alive")
    merge(finished, capsys)
    assert cli(capsys, "task", "cleanup", TASK, "--keep")[0] == 0
    assert finished["workspace"].exists()
    assert merge_status(capsys)["next_step"] == "nothing: merged into main"


def test_cleanup_never_loses_uncommitted_work(finished, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup=False)
    merge(finished, capsys)
    (finished["workspace"] / "notes.txt").write_text("not committed\n")
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert (code, out["error"]["code"]) == (3, "workspace_not_clean")
    assert finished["workspace"].exists()


def test_cleanup_always_removes_it_on_merge(finished, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup=True)
    merge(finished, capsys)
    assert not finished["workspace"].exists()


def test_only_a_merged_task_is_cleaned_up(finished, capsys):  # noqa: F811
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert (code, out["error"]["code"]) == (3, "invalid_transition")


def merged_ctx(finished, capsys):  # noqa: F811
    from swfactory.app import task_context
    from swfactory.store.state import TaskStore

    set_git(finished["repo"], cleanup=False)
    merge(finished, capsys)
    return task_context.Context(finished["repo"].root, TaskStore(finished["repo"].root / ".factory" / "state"))


def tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if ".git" not in p.parts) if root.exists() else []


def test_cleanup_preview_changes_nothing_and_lists_ignored_files(finished, capsys):  # noqa: F811
    from swfactory.board import server

    workspace = finished["workspace"]
    (workspace / ".gitignore").write_text(".env\nnode_modules/\n")
    git("add", ".gitignore", cwd=workspace)
    git("commit", "-q", "-m", "ignore", cwd=workspace)
    ctx = merged_ctx(finished, capsys)
    (workspace / ".env").write_text("SECRET=1\n")
    (workspace / "node_modules").mkdir()
    (workspace / "node_modules" / "x.js").write_text("x\n")
    before, state = tree(workspace), tree(finished["repo"].root / ".factory" / "state")
    data, _ = server.act(server.CLEANUP_TASK, {"task": TASK, "preview": True}, ctx)
    assert data["path"] == str(workspace) and data["branch"] == BRANCH and data["archive_hook"] is False
    assert data["refusal"] is None and data["uncommitted_count"] == 0
    assert data["ignored_count"] == 2 and set(data["ignored"]) == {".env", "node_modules/"}
    assert data["steps"][0].startswith("Remove the workspace") and BRANCH in data["steps"][1]
    assert (tree(workspace), tree(finished["repo"].root / ".factory" / "state")) == (before, state)
    assert git("branch", "--list", BRANCH, cwd=finished["repo"].root) != ""
    removed, _ = server.act(server.CLEANUP_TASK, {"task": TASK}, ctx)  # no preview: the CLI's code
    assert removed["workspace_removed"] is True and not workspace.exists()


def test_cleanup_preview_shows_the_refusal_for_uncommitted_files(finished, capsys):  # noqa: F811
    from swfactory.board import server
    from swfactory.core.output import FactoryError

    ctx = merged_ctx(finished, capsys)
    (finished["workspace"] / "notes.txt").write_text("not committed\n")
    data, _ = server.act(server.CLEANUP_TASK, {"task": TASK, "preview": True}, ctx)
    assert data["refusal"]["code"] == "workspace_not_clean" and data["refusal"]["details"] == ["?? notes.txt"]
    with pytest.raises(FactoryError) as refused:
        server.act(server.CLEANUP_TASK, {"task": TASK}, ctx)
    assert refused.value.code == "workspace_not_clean" and finished["workspace"].exists()


def test_cleanup_is_refused_while_an_agent_runs_in_the_workspace(finished, capsys):  # noqa: F811
    from launcher_support import set_liveness

    from swfactory.board import server
    from swfactory.store import runs

    ctx = merged_ctx(finished, capsys)
    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    set_liveness(state, run["id"], "alive")
    data, _ = server.act(server.CLEANUP_TASK, {"task": TASK, "preview": True}, ctx)
    assert data["refusal"]["code"] == "workspace_in_use" and run["id"] in data["refusal"]["details"][0]
    assert run["role"] in data["refusal"]["message"]
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert (code, out["error"]["code"]) == (3, "workspace_in_use")
    assert finished["workspace"].exists()
    set_liveness(state, run["id"], "finished")
    assert cli(capsys, "task", "cleanup", TASK)[0] == 0
    assert not finished["workspace"].exists()


def test_cleanup_always_closes_ended_terminals_and_cleans_up(finished, fake_orca, capsys):  # noqa: F811
    from launcher_support import set_liveness

    from swfactory.store import runs

    set_git(finished["repo"], cleanup=True)
    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run["id"], lambda r: r.update(terminal={"opener": "orca", "ref": "term_1"}))
    set_liveness(state, run["id"], "finished")
    merge(finished, capsys)
    assert not finished["workspace"].exists()
    assert any(c[:3] == ["terminal", "close", "--terminal"] and c[3] == "term_1"
               for c in fake_orca.calls())


def test_cleanup_always_never_closes_running_terminal_and_retries_on_sync(finished, fake_orca, capsys):  # noqa: F811
    from launcher_support import set_liveness

    from swfactory.store import config, runs

    set_git(finished["repo"], cleanup=True)
    state = finished["repo"].root / ".factory" / "state"
    run1 = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run1["id"], lambda r: r.update(terminal={"opener": "orca", "ref": "term_1"}))
    set_liveness(state, run1["id"], "finished")
    run2 = runs.create(state, {"kind": "task", "id": TASK}, "reviewer", "claude", "p",
                       str(finished["workspace"]), "review")
    runs.update(state, run2["id"], lambda r: r.update(terminal={"opener": "orca", "ref": "term_2"}))
    set_liveness(state, run2["id"], "alive")

    task, _ = merge(finished, capsys)
    assert finished["workspace"].exists()
    assert not any(c[:2] == ["terminal", "close"] for c in fake_orca.calls())
    cfg = config.load_config(finished["repo"].root / ".factory" / "config.toml")
    record = finished["store"].read_task(TASK)
    assert task_cleanup.cleanup_pending(record, cfg) is True
    assert "cleanup pending" in task["next_step"]
    assert any("still runs" in w for w in (record.get("merge_warnings") or []))

    # Once all runs have ended, the next sync closes their terminals and cleans up.
    set_liveness(state, run2["id"], "finished")
    code, out = cli(capsys, "sync")
    assert code == 0, out
    assert not finished["workspace"].exists()
    closed = [c[3] for c in fake_orca.calls() if c[:3] == ["terminal", "close", "--terminal"]]
    assert {"term_1", "term_2"}.issubset(set(closed))
    assert merge_status(capsys)["next_step"] == "nothing: merged into main"
    assert not (finished["store"].read_task(TASK).get("merge_warnings") or [])


def test_cleanup_always_retries_after_uncommitted_files_removed(finished, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup=True)
    note = finished["workspace"] / "notes.txt"
    note.write_text("not committed\n")
    merge(finished, capsys)
    assert finished["workspace"].exists()
    note.unlink()
    code, out = cli(capsys, "sync")
    assert code == 0, out
    assert not finished["workspace"].exists()


def test_retry_cleanups_never_raises_from_sync(finished, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup=True)
    (finished["workspace"] / "notes.txt").write_text("not committed\n")
    merge(finished, capsys)
    code, out = cli(capsys, "sync")
    assert code == 0, out
    assert any("was kept" in w for w in out["warnings"])



def test_a_merge_seen_twice_is_recorded_and_tidied_once(finished, capsys, monkeypatch):  # noqa: F811
    """`watch_merges` and Autopilot's own merge both notice it, each having read `to_merge`."""
    tidied = []
    monkeypatch.setattr(task_merges, "_after_merge", lambda *a: tidied.append(a) or [])
    ctx = task_context()
    for _ in range(2):
        task_merges.apply_merge(TASK, "to_merge", True, "2026-12-27T12:00:00Z", False, ctx)
    events = (ctx.store.root / f"{TASK}.events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(tidied) == 1
    assert [json.loads(e)["event"] for e in events].count("merged") == 1


def test_auto_cleanup_waits_10_minutes_quiet_then_retires_idle_agents(finished, fake_orca, monkeypatch, capsys):  # noqa: F811
    from launcher_support import FakeLauncher

    from swfactory.core import clock
    from swfactory.store import runs

    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run["id"], lambda r: r.update(
        agent_state="idle",
        last_event_at="2026-12-28T10:00:00Z",
        terminal={"opener": "orca", "ref": "term_idle"},
    ))
    now_at = ["2026-12-28T10:05:00Z"]
    monkeypatch.setattr(clock, "now", lambda: now_at[0])

    with FakeLauncher(state, run["id"]) as launcher:
        branch = finished["store"].read_task(TASK)["workspace"]["branch"]
        git("merge", "-q", "--no-ff", "-m", "merge", branch, cwd=finished["repo"].root)
        # Merged right now (quiet 0s, or 5m after last_event): kept with no warning
        finished["store"].update_task(TASK, lambda s: {**s, "state": "to_merge"}, "reset")
        task_merges.apply_merge(TASK, "to_merge", True, "2026-12-28T10:00:00Z", False, task_context())
        assert finished["workspace"].exists()
        assert runs.liveness_of(state, run["id"]) == "alive"
        assert launcher.requests == []
        assert not (finished["store"].read_task(TASK).get("merge_warnings") or [])

        # Merged > 10m ago, but last_event_at was 5m ago -> still quiet < 10m
        runs.update(state, run["id"], lambda r: r.update(last_event_at="2026-12-28T10:06:00Z"))
        now_at[0] = "2026-12-28T10:12:00Z"
        assert cli(capsys, "sync")[0] == 0
        assert finished["workspace"].exists()
        assert runs.liveness_of(state, run["id"]) == "alive"

        # Now both merged_at and last_event_at are >= 10m quiet
        now_at[0] = "2026-12-28T10:16:00Z"
        assert cli(capsys, "sync")[0] == 0

    assert not finished["workspace"].exists()
    assert any(req["command"] == "stop" for req in launcher.requests)
    assert runs.liveness_of(state, run["id"]) == "finished"
    assert any(c[:4] == ["terminal", "close", "--terminal", "term_idle"] for c in fake_orca.calls())


def test_auto_cleanup_dirty_worktree_keeps_idle_agent_and_warns(finished, fake_orca, monkeypatch, capsys):  # noqa: F811
    from launcher_support import FakeLauncher

    from swfactory.core import clock
    from swfactory.store import runs

    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run["id"], lambda r: r.update(
        agent_state="idle",
        last_event_at="2026-12-28T09:00:00Z",
        terminal={"opener": "orca", "ref": "term_dirty"},
    ))
    monkeypatch.setattr(clock, "now", lambda: "2026-12-28T12:00:00Z")
    (finished["workspace"] / "notes.txt").write_text("uncommitted\n")

    with FakeLauncher(state, run["id"]) as launcher:
        branch = finished["store"].read_task(TASK)["workspace"]["branch"]
        git("merge", "-q", "--no-ff", "-m", "merge", branch, cwd=finished["repo"].root)
        code, out = cli(capsys, "status")
        assert code == 0, out

    assert finished["workspace"].exists()
    assert runs.liveness_of(state, run["id"]) == "alive"
    assert launcher.requests == []
    assert not any(c[:2] == ["terminal", "close"] for c in fake_orca.calls())
    assert any("was kept" in w and "uncommitted" in w
               for w in (finished["store"].read_task(TASK).get("merge_warnings") or []))


def test_auto_cleanup_skips_own_run_from_swfactory_run(finished, monkeypatch, capsys):  # noqa: F811
    from launcher_support import FakeLauncher

    from swfactory.core import clock
    from swfactory.store import runs

    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run["id"], lambda r: r.update(
        agent_state="idle", last_event_at="2026-12-28T09:00:00Z"))
    monkeypatch.setattr(clock, "now", lambda: "2026-12-28T12:00:00Z")
    monkeypatch.setenv("SWFACTORY_RUN", run["id"])

    with FakeLauncher(state, run["id"]) as launcher:
        branch = finished["store"].read_task(TASK)["workspace"]["branch"]
        git("merge", "-q", "--no-ff", "-m", "merge", branch, cwd=finished["repo"].root)
        cli(capsys, "status")

    assert finished["workspace"].exists()
    assert runs.liveness_of(state, run["id"]) == "alive"
    assert launcher.requests == []


def test_auto_cleanup_off_leaves_idle_agent_and_workspace_open(finished, fake_orca, monkeypatch, capsys):  # noqa: F811
    from launcher_support import FakeLauncher

    from swfactory.core import clock
    from swfactory.store import runs

    set_git(finished["repo"], cleanup=False)
    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run["id"], lambda r: r.update(
        agent_state="idle",
        last_event_at="2026-12-28T09:00:00Z",
        terminal={"opener": "orca", "ref": "term_keep"},
    ))
    monkeypatch.setattr(clock, "now", lambda: "2026-12-28T12:00:00Z")

    with FakeLauncher(state, run["id"]) as launcher:
        task, _ = merge(finished, capsys)

    assert finished["workspace"].exists()
    assert runs.liveness_of(state, run["id"]) == "alive"
    assert launcher.requests == []
    assert not any(c[:2] == ["terminal", "close"] for c in fake_orca.calls())
    assert task["next_step"] == "nothing: merged into main"


def test_explicit_cleanup_and_preview_retire_idle_agents_immediately(finished, fake_orca, capsys):  # noqa: F811
    from launcher_support import FakeLauncher

    from swfactory.board import server
    from swfactory.store import runs

    set_git(finished["repo"], cleanup=False)
    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run["id"], lambda r: r.update(
        agent_state="idle",
        last_event_at=runs.now(),
        terminal={"opener": "orca", "ref": "term_now"},
    ))
    merge(finished, capsys)
    ctx = task_context()

    with FakeLauncher(state, run["id"]) as launcher:
        preview, _ = server.act(server.CLEANUP_TASK, {"task": TASK, "preview": True}, ctx)
        assert preview["refusal"] is None
        assert any("Stop" in step and "idle" in step for step in preview["steps"])
        assert runs.liveness_of(state, run["id"]) == "alive"

        removed, _ = server.act(server.CLEANUP_TASK, {"task": TASK}, ctx)

    assert removed["workspace_removed"] is True
    assert not finished["workspace"].exists()
    assert any(req["command"] == "stop" for req in launcher.requests)
    assert runs.liveness_of(state, run["id"]) == "finished"
    assert any(c[:4] == ["terminal", "close", "--terminal", "term_now"] for c in fake_orca.calls())


def test_new_lead_launch_retires_idle_agents_first(finished, fake_orca, capsys):  # noqa: F811
    from launcher_support import FakeLauncher

    from swfactory.store import runs

    state = finished["repo"].root / ".factory" / "state"
    run = runs.list_runs(state, {"kind": "task", "id": TASK})[0]
    runs.update(state, run["id"], lambda r: r.update(
        agent_state="idle", terminal={"opener": "orca", "ref": "term_old"}))
    assert cli(capsys, "task", "rework", TASK, "--feedback", "fix x")[0] == 0

    with FakeLauncher(state, run["id"]) as launcher:
        code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")

    assert code == 0, out
    assert any(req["command"] == "stop" for req in launcher.requests)
    assert runs.liveness_of(state, run["id"]) == "finished"
    assert any(c[:4] == ["terminal", "close", "--terminal", "term_old"] for c in fake_orca.calls())
