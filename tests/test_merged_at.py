"""`merged_at` is the time of the merge, as git or the pull request tell it, and `task merged` can
be repeated."""

from datetime import UTC, datetime

import pytest
from conftest import git
from test_claim_launch import TASK
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_merge import cli, row
from test_publish import done as finished  # noqa: F401

from swfactory import git as factory_git

HOUR_AGO = "2026-01-02T10:00:00Z"
LATER = "2026-01-03T10:00:00Z"


@pytest.fixture
def at(monkeypatch):
    """Run git with a fixed committer date."""

    def run(when, *args, cwd):
        with monkeypatch.context() as env:
            env.setenv("GIT_COMMITTER_DATE", when)
            return git(*args, cwd=cwd)

    return run


def commit(at, when, cwd, message="later"):
    at(when, "commit", "-q", "--allow-empty", "-m", message, cwd=cwd)


def branch_of(store):
    return store.read_task(TASK)["workspace"]["branch"]


def recorded(capsys, store):
    assert row(capsys, TASK)[0]["state"] == "done"
    return store.read_task(TASK)["merged_at"]


def test_merged_at_is_the_merge_commit_time(finished, at, capsys):  # noqa: F811
    root, store = finished["repo"].root, finished["store"]
    commit(at, "2026-01-01T10:00:00Z", root, "base moved before the merge")
    at(HOUR_AGO, "merge", "-q", "--no-ff", "-m", "merge", branch_of(store), cwd=root)
    commit(at, LATER, root)
    assert recorded(capsys, store) == HOUR_AGO


def test_merged_at_of_a_fast_forward_is_the_tip_time(finished, at, capsys):  # noqa: F811
    root, store = finished["repo"].root, finished["store"]
    at(HOUR_AGO, "commit", "-q", "--amend", "--no-edit", cwd=finished["workspace"])
    git("merge", "-q", "--ff-only", branch_of(store), cwd=root)
    commit(at, LATER, root)
    assert recorded(capsys, store) == HOUR_AGO


def test_merged_at_through_another_branch_is_when_it_reached_the_base(finished, at, capsys):  # noqa: F811
    root, store = finished["repo"].root, finished["store"]
    git("switch", "-q", "-c", "integration", cwd=root)
    commit(at, "2026-01-01T09:00:00Z", root)
    at("2026-01-01T10:00:00Z", "merge", "-q", "--no-ff", "-m", "inner", branch_of(store), cwd=root)
    git("switch", "-q", "main", cwd=root)
    at(HOUR_AGO, "merge", "-q", "--no-ff", "-m", "outer", "integration", cwd=root)
    assert recorded(capsys, store) == HOUR_AGO


def test_merged_at_is_unknown_to_git_for_unmerged_work(finished):  # noqa: F811
    assert factory_git.merged_at(branch_of(finished["store"]), "main", finished["repo"].root) is None


def test_merged_at_of_a_task_without_commits_is_when_it_was_seen(finished, capsys):  # noqa: F811
    root, store = finished["repo"].root, finished["store"]
    git("merge", "-q", "--no-ff", "-m", "merge", branch_of(store), cwd=root)
    store.update_task(TASK, lambda s: {**s, "commits": []}, "x")
    before = datetime.now(UTC).replace(microsecond=0)
    assert datetime.fromisoformat(recorded(capsys, store)) >= before


def test_task_merged_takes_merged_at_from_the_pull_request(finished, fake_gh, capsys):  # noqa: F811
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, state="MERGED", mergedAt="2026-10-20T10:00:00Z")
    assert cli(capsys, "task", "merged", TASK)[0] == 0
    assert finished["store"].read_task(TASK)["merged_at"] == "2026-10-20T10:00:00Z"


@pytest.mark.parametrize("gh_works", [True, False])
def test_task_merged_takes_merged_at_from_git(finished, fake_gh, at, capsys, gh_works):  # noqa: F811
    """With a pull request that is not merged there, or no usable gh, the local merge tells."""
    root, store = finished["repo"].root, finished["store"]
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    if not gh_works:
        fake_gh.fail()
    at(HOUR_AGO, "merge", "-q", "--no-ff", "-m", "merge", branch_of(store), cwd=root)
    assert cli(capsys, "task", "merged", TASK)[0] == 0
    assert store.read_task(TASK)["merged_at"] == HOUR_AGO


def test_task_merged_again_changes_nothing(finished, capsys):  # noqa: F811
    store = finished["store"]
    assert cli(capsys, "task", "merged", TASK)[0] == 0
    before = store.read_task(TASK)
    code, out = cli(capsys, "task", "merged", TASK)
    assert code == 0, out
    assert out["data"] == {"task": TASK, "state": "done", "already": True}
    assert store.read_task(TASK) == before


def test_task_merged_still_refuses_an_unfinished_task(ready_to_finish, capsys):  # noqa: F811
    code, out = cli(capsys, "task", "merged", TASK)
    assert (code, out["error"]["code"]) == (3, "not_merged")
