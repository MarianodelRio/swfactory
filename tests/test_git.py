"""Tests for git helpers (`swfactory.adapters.git`)."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import Repo
from conftest import git as run_git

from swfactory.adapters import git


def test_parse_worktree_heads_handles_detached_bare_and_windows_paths() -> None:
    main_sha = "1" * 40
    detached_sha = "2" * 40
    win_sha = "3" * 40
    porcelain = (
        "worktree /tmp/bare-main.git\n"
        "bare\n"
        "\n"
        "worktree /tmp/wt-branch\n"
        f"HEAD {main_sha}\n"
        "branch refs/heads/feat\n"
        "\n"
        "worktree /tmp/wt-detached\n"
        f"HEAD {detached_sha}\n"
        "detached\n"
        "\n"
        "worktree /tmp/wt-prunable\n"
        f"HEAD {detached_sha}\n"
        "detached\n"
        "prunable gitdir file points to non-existent location\n"
        "\n"
        "worktree C:/Users/dev/repo-win\n"
        f"HEAD {win_sha}\n"
        "branch refs/heads/main\n"
    )

    got = git._parse_worktree_heads(porcelain)

    assert got == {
        Path("/tmp/wt-branch").resolve(): main_sha,
        Path("/tmp/wt-detached").resolve(): detached_sha,
        Path("C:/Users/dev/repo-win").resolve(): win_sha,
    }


def test_worktree_heads_returns_main_and_worktree_commits(repo: Repo) -> None:
    wt = repo.add_worktree("feat")
    wt_commit = repo.commit("f.txt", "hi\n", "work", cwd=wt)
    main_commit = git.head(repo.root)
    assert main_commit is not None

    got = git.worktree_heads(repo.root)

    assert got[repo.root.resolve()] == main_commit
    assert got[wt.resolve()] == wt_commit


def test_worktree_heads_returns_empty_on_git_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(git, "_try", lambda args, cwd=None: None)
    assert git.worktree_heads(tmp_path) == {}


def test_first_version_tag_returns_oldest_version_tag_containing_commit(repo: Repo) -> None:
    c0 = repo.commit("a.txt", "0\n", "c0")
    run_git("tag", "v1.3.0", c0, cwd=repo.root)
    c1 = repo.commit("a.txt", "1\n", "c1")
    run_git("tag", "nightly", c1, cwd=repo.root)
    assert git.first_version_tag(c1, repo.root) is None

    c2 = repo.commit("a.txt", "2\n", "c2")
    run_git("tag", "v1.10.0", c2, cwd=repo.root)
    run_git("tag", "-a", "v1.4.0", "-m", "1.4.0", c2, cwd=repo.root)
    assert git.first_version_tag(c1, repo.root) == "v1.4.0"


def test_first_version_tag_handles_missing_commit_and_empty_sha(repo: Repo) -> None:
    assert git.first_version_tag("0" * 40, repo.root) is None
    assert git.first_version_tag("", repo.root) is None


def test_changed_files_lists_a_renamed_file_by_both_names(repo: Repo) -> None:
    repo.commit("src/old_name.py", "x = 1\n" * 20, "a file")
    wt = repo.add_worktree("rename")
    run_git("mv", "src/old_name.py", "src/new_name.py", cwd=wt)
    run_git("commit", "-qm", "rename", cwd=wt)
    # someone else editing `old_name.py` must still overlap with this task
    assert set(git.changed_files("main", wt)) == {"src/old_name.py", "src/new_name.py"}
