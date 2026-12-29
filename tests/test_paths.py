from __future__ import annotations

from pathlib import Path

import pytest
from conftest import Repo

from swfactory.adapters import git
from swfactory.core.output import EXIT_PRECONDITION, EXIT_UNAVAILABLE, FactoryError
from swfactory.store import paths


def test_main_checkout_and_state_dir_are_the_same_from_main_and_worktree(repo: Repo) -> None:
    worktree = repo.add_worktree("feature")
    root = repo.root.resolve()
    assert paths.main_checkout(repo.root) == root
    assert paths.main_checkout(worktree) == root
    assert paths.state_dir(repo.root) == root / ".factory" / "state"
    assert paths.state_dir(worktree) == paths.state_dir(repo.root)


def test_repo_root_and_changes_dir_follow_the_current_checkout(repo: Repo) -> None:
    worktree = repo.add_worktree("feature")
    assert paths.repo_root(repo.root) == repo.root.resolve()
    assert paths.repo_root(worktree) == worktree.resolve()
    assert paths.changes_dir(repo.root) == repo.root.resolve() / ".factory" / "changes"
    assert paths.changes_dir(worktree) == worktree.resolve() / ".factory" / "changes"


def test_works_from_a_subdirectory(repo: Repo) -> None:
    worktree = repo.add_worktree("feature")
    sub = worktree / "src" / "pkg"
    sub.mkdir(parents=True)
    assert paths.repo_root(sub) == worktree.resolve()
    assert paths.state_dir(sub) == repo.root.resolve() / ".factory" / "state"


def test_defaults_to_the_current_directory(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    worktree = repo.add_worktree("feature")
    monkeypatch.chdir(worktree)
    assert paths.repo_root() == worktree.resolve()
    assert paths.main_checkout() == repo.root.resolve()


def test_does_not_create_directories(repo: Repo) -> None:
    paths.state_dir(repo.root)
    paths.changes_dir(repo.root)
    assert not (repo.root / ".factory").exists()


@pytest.mark.integration
def test_outside_a_git_repo_is_not_a_git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    for function in (paths.repo_root, paths.main_checkout, paths.state_dir, paths.changes_dir):
        with pytest.raises(FactoryError) as caught:
            function(plain)
        assert caught.value.code == "not_a_git_repo"
        assert caught.value.exit_code == EXIT_PRECONDITION


def test_git_missing_is_git_unavailable(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(FactoryError) as caught:
        paths.state_dir(repo.root)
    assert caught.value.code == "git_unavailable"
    assert caught.value.exit_code == EXIT_UNAVAILABLE


def test_main_checkout_asks_git_once_per_directory(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    from swfactory.adapters import git

    paths._MAIN.clear()
    calls: list[Path | None] = []
    real = git.worktree_paths
    monkeypatch.setattr(git, "worktree_paths", lambda cwd=None: calls.append(cwd) or real(cwd))
    worktree = repo.add_worktree("cached")
    for _ in range(3):
        assert paths.main_checkout(worktree) == repo.root.resolve()
        assert paths.state_dir(worktree) == repo.root.resolve() / ".factory" / "state"
    assert len(calls) == 1


@pytest.mark.integration
def test_a_worktree_whose_repository_cannot_be_seen_says_so(tmp_path: Path) -> None:
    worktree = tmp_path / "task"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {(tmp_path / 'hidden' / '.git' / 'worktrees' / 'task').as_posix()}\n")
    with pytest.raises(FactoryError) as caught:
        paths.repo_root(worktree)
    assert caught.value.code == "not_a_git_repo" and "BypassSandbox" in (caught.value.next or "")


def test_a_lost_worktree_is_told_from_its_git_file_whatever_git_says(tmp_path: Path, repo: Repo) -> None:
    nested = tmp_path / "task" / "src"
    nested.mkdir(parents=True)
    (tmp_path / "task" / ".git").write_text("gitdir: ../hidden/.git/worktrees/task\n")
    assert git._lost_worktree(nested)
    assert not git._lost_worktree(repo.root) and not git._lost_worktree(repo.add_worktree("here"))
