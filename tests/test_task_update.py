"""The base branch moving while a task runs: `base_ref`, `behind` and `task update`."""

# ruff: noqa: F811  (the imported fixture is used by name as a test argument)

import json

import pytest
from conftest import CHANGE, TASK
from conftest import git as run_git
from review_support import deliver_review
from test_finish import ready_to_finish  # noqa: F401 (fixture)

from swfactory.adapters import git
from swfactory.app import task_context
from swfactory.app.task import catalog as task_catalog
from swfactory.cli.dispatch import main


def advance_remote(repo, files, name="other"):
    """Commit each of `files` on origin/main from a second clone and fetch it, leaving the local
    `main` behind."""
    clone = repo.root.parent / name
    run_git("clone", "-q", str(repo.remote), str(clone), cwd=repo.root.parent)
    commits = [repo.commit(path, content, f"base: {path}", cwd=clone) for path, content in files.items()]
    run_git("push", "-q", "origin", "main", cwd=clone)
    run_git("fetch", "-q", "origin", cwd=repo.root)
    return commits


def command(capsys, *args):
    code = main([*args, "--json", "--full"])
    return code, json.loads(capsys.readouterr().out)


def verify_and_review(world, capsys, tmp_path):
    assert main(["task", "verify", TASK]) == 0
    (tmp_path / "again.txt").write_text("calendar still shows 4 occurrences")
    assert main(["task", "verify", TASK, "--manual", "AC-02", "--evidence", str(tmp_path / "again.txt")]) == 0
    deliver_review(tmp_path)
    capsys.readouterr()


# base_ref

def test_base_ref_is_origin_when_local_is_behind_or_diverged(repo):
    assert git.base_ref("main", repo.root) == "main"  # equal: local contains origin/main
    advance_remote(repo, {"a.txt": "a\n"})
    assert git.base_ref("main", repo.root) == "origin/main"
    repo.commit("local.txt", "l\n", "local only")
    assert git.base_ref("main", repo.root) == "origin/main"


def test_base_ref_is_local_when_ahead_or_without_remote(repo):
    repo.commit("local.txt", "l\n", "local only")
    assert git.base_ref("main", repo.root) == "main"
    run_git("remote", "remove", "origin", cwd=repo.root)
    assert git.base_ref("main", repo.root) == "main"


def test_base_ref_keeps_the_base_work_out_of_the_task(ready_to_finish, capsys, tmp_path):
    repo, store, workspace = (ready_to_finish[k] for k in ("repo", "store", "workspace"))
    upstream = advance_remote(repo, {"src/payments/other.py": "x = 1\n"})
    run_git("merge", "-q", "--no-edit", "origin/main", cwd=workspace)
    verify_and_review(ready_to_finish, capsys, tmp_path)

    assert store.read_task(TASK)["review_runs"][-1]["base_commit"] == upstream[-1]

    code, out = command(capsys, "task", "finish", TASK, "--memory", "none")
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["scope_warnings"] == []
    assert upstream[-1] not in record["commits"]
    assert len(record["commits"]) == 2  # the task's commit and its merge of the base


# behind

def test_behind_counts_the_base_commits_the_task_lacks(ready_to_finish, capsys):
    code, out = command(capsys, "task", "show", TASK)
    assert code == 0 and out["data"]["behind"] == 0
    advance_remote(ready_to_finish["repo"], {"a.txt": "a\n", "b.txt": "b\n"})
    code, out = command(capsys, "task", "show", TASK)
    assert code == 0 and out["data"]["behind"] == 2


def test_behind_is_null_without_a_workspace(ready_to_finish, capsys):
    ready_to_finish["store"].update_task(TASK, lambda s: {**s, "workspace": None}, "test")
    code, out = command(capsys, "task", "show", TASK)
    assert code == 0 and out["data"]["behind"] is None


def test_finish_warns_when_behind_but_still_finishes(ready_to_finish, capsys):
    advance_remote(ready_to_finish["repo"], {"a.txt": "a\n", "b.txt": "b\n"})
    code, out = command(capsys, "task", "finish", TASK, "--memory", "none")
    assert code == 0, out
    assert out["data"]["state"] == "to_merge"
    assert ("the base moved 2 commits since this branch: run `swfactory task update` and verify again"
            in out["warnings"])


def test_finish_does_not_warn_when_behind_is_zero(ready_to_finish, capsys):
    code, out = command(capsys, "task", "finish", TASK, "--memory", "none")
    assert code == 0, out
    assert not any("base moved" in w for w in out["warnings"])


# task update

def test_task_update_merges_the_base_and_keeps_the_approval(ready_to_finish, capsys):
    repo, store, workspace = (ready_to_finish[k] for k in ("repo", "store", "workspace"))
    # The base also carries a different design.md: it must not touch the approval.
    design_path = f".factory/changes/{next((repo.root / '.factory/changes').iterdir()).name}/design.md"
    clone_files = {"a.txt": "a\n", design_path: "# rewritten on the base\n"}
    upstream = advance_remote(repo, clone_files)
    before = store.read_task(TASK)
    code, out = command(capsys, "task", "update", TASK)
    assert code == 0, out
    data = out["data"]
    assert data["behind"] == 0 and data["conflicts"] == [] and data["base"] == "origin/main"
    assert data["commit"] == run_git("rev-parse", "HEAD", cwd=workspace)
    assert git.is_ancestor(upstream[-1], "HEAD", workspace)
    code, out = command(capsys, "task", "show", TASK)
    assert out["data"]["behind"] == 0
    assert out["data"]["state"] == before["state"]
    assert out["data"]["record"]["blocked_reason"] is None
    assert task_catalog.catalog(task_context.Context(repo.root, store))[TASK]["approved"]
    assert CHANGE in out["data"]["change"]


def test_task_update_fetches_first(ready_to_finish, capsys):
    repo = ready_to_finish["repo"]
    advance_remote(repo, {"a.txt": "a\n"})
    run_git("update-ref", "refs/remotes/origin/main", "main", cwd=repo.root)  # forget the fetch
    code, out = command(capsys, "task", "update", TASK)
    assert code == 0, out
    assert (ready_to_finish["workspace"] / "a.txt").exists()


def test_task_update_when_already_up_to_date(ready_to_finish, capsys):
    workspace = ready_to_finish["workspace"]
    head = run_git("rev-parse", "HEAD", cwd=workspace)
    code, out = command(capsys, "task", "update", TASK)
    assert code == 0, out
    assert out["data"]["commit"] == head and out["data"]["behind"] == 0


def test_task_update_leaves_conflicts_in_progress(ready_to_finish, capsys):
    repo, store, workspace = (ready_to_finish[k] for k in ("repo", "store", "workspace"))
    advance_remote(repo, {"src/bookings/model.py": "RULE = 'daily'\n"})
    state = store.read_task(TASK)["state"]
    code, out = command(capsys, "task", "update", TASK)
    assert code == 0, out
    assert out["data"]["conflicts"] == ["src/bookings/model.py"]
    assert out["data"]["commit"] is None and out["data"]["behind"] == 1
    assert "git commit" in out["data"]["next"]
    assert run_git("rev-parse", "-q", "--verify", "MERGE_HEAD", cwd=workspace)
    assert store.read_task(TASK)["state"] == state
    # Running it again with the merge in progress refuses.
    code, out = command(capsys, "task", "update", TASK)
    assert code == 3 and out["error"]["code"] == "workspace_not_clean"


def test_task_update_refuses_uncommitted_changes(ready_to_finish, capsys):
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    advance_remote(repo, {"a.txt": "a\n"})
    (workspace / "src/bookings/model.py").write_text("RULE = 'dirty'\n")
    code, out = command(capsys, "task", "update", TASK)
    assert code == 3 and out["error"]["code"] == "workspace_not_clean"
    assert out["error"]["details"] == ["src/bookings/model.py"]
    assert not (workspace / "a.txt").exists()


@pytest.mark.parametrize("task_state", ["blocked", "to_merge"])
def test_task_update_does_not_change_the_state(ready_to_finish, capsys, task_state):
    repo, store = ready_to_finish["repo"], ready_to_finish["store"]
    advance_remote(repo, {"a.txt": "a\n"})
    store.update_task(TASK, lambda s: {**s, "state": task_state}, "test")
    code, out = command(capsys, "task", "update", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["state"] == task_state


def test_task_update_warns_when_the_branch_moves_in_review_or_to_merge(ready_to_finish, capsys):
    repo, store = ready_to_finish["repo"], ready_to_finish["store"]
    advance_remote(repo, {"a.txt": "a\n"})
    store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "test")
    code, out = command(capsys, "task", "update", TASK)
    assert code == 0, out
    assert any("ran on the previous commit" in w for w in out["warnings"]), out["warnings"]


def test_task_update_waits_for_no_verify(ready_to_finish, capsys):
    from swfactory.store import locks

    store = ready_to_finish["store"]
    advance_remote(ready_to_finish["repo"], {"a.txt": "a\n"})
    with locks.task_verify(store.root, TASK):
        code, out = command(capsys, "task", "update", TASK)
    assert code == 3 and out["error"]["code"] == "verify_running"
    assert not (ready_to_finish["workspace"] / "a.txt").exists()
