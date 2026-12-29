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


def test_reading_scope_memoises_ref_queries_and_leaves_outside_unchanged(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    c0 = repo.commit("a.txt", "0\n", "c0")
    wt = repo.add_worktree("feat")
    c1 = repo.commit("b.txt", "1\n", "c1", cwd=wt)
    calls: list[tuple[tuple[str, ...], Path | None]] = []
    real_run = git.run

    def spy(args: list[str], cwd: Path | None = None, timeout: float | None = None) -> str:
        calls.append((tuple(args), cwd))
        return real_run(args, cwd, timeout)

    monkeypatch.setattr(git, "run", spy)

    assert git.commit_of("main", wt) == c0
    assert git.commit_of("main", wt) == c0
    assert len(calls) == 2  # outside reading(): not memoised

    calls.clear()
    with git.reading():
        assert git.commit_of("main", wt) == c0
        assert git.commit_of("main", wt) == c0
        assert git.ref_exists("main", wt) is True
        assert git.is_ancestor(c0, c1, wt) is True
        assert git.is_ancestor(c0, c1, wt) is True
        assert git.merge_base("main", wt) == c0
        assert git.merge_base("main", wt) == c0
        files = git.changed_files("main", wt)
        assert files == ["b.txt"]
        files.append("mutated.txt")
        assert git.changed_files("main", wt) == ["b.txt"]
        assert git.head(wt) == c1
        assert git.head(wt) == c1
    # commit_of("main") + is_ancestor(c0, c1) + merge_base("main") [rev-parse origin/main,
    # is_ancestor(origin/main, main), merge-base origin/main HEAD] + changed_files("main") + head() = 7 calls total
    assert len(calls) == 7


def test_reading_scope_keys_head_by_cwd_and_shares_branches_across_worktrees(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    c0 = repo.commit("a.txt", "0\n", "c0")
    wt1 = repo.add_worktree("wt1")
    c1 = repo.commit("b.txt", "1\n", "c1", cwd=wt1)
    wt2 = repo.add_worktree("wt2")
    c2 = repo.commit("c.txt", "2\n", "c2", cwd=wt2)
    calls: list[tuple[tuple[str, ...], Path | None]] = []
    real_run = git.run

    def spy(args: list[str], cwd: Path | None = None, timeout: float | None = None) -> str:
        calls.append((tuple(args), cwd))
        return real_run(args, cwd, timeout)

    monkeypatch.setattr(git, "run", spy)

    with git.reading():
        assert git.commit_of("main", wt1) == c0
        assert git.commit_of("main", wt2) == c0
        assert git.is_ancestor(c0, "main", wt1) is True
        assert git.is_ancestor(c0, "main", wt2) is True
        shared_calls = len(calls)

        assert git.commit_of("HEAD", wt1) == c1
        assert git.commit_of("HEAD", wt2) == c2
        assert git.head(wt1) == c1
        assert git.head(wt2) == c2
        assert git.is_ancestor(c1, "HEAD", wt1) is True
        assert git.is_ancestor(c1, "HEAD", wt2) is False
        assert git.changed_files("main", wt1) == ["b.txt"]
        assert git.changed_files("main", wt2) == ["c.txt"]

    assert shared_calls == 2  # one commit_of("main"), one is_ancestor(c0, "main") across both worktrees


def test_reading_scope_nested_reuses_outer_and_sees_new_commits_outside(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    c0 = repo.commit("a.txt", "0\n", "c0")
    calls: list[tuple[str, ...]] = []
    real_run = git.run

    def spy(args: list[str], cwd: Path | None = None, timeout: float | None = None) -> str:
        calls.append(tuple(args))
        return real_run(args, cwd, timeout)

    monkeypatch.setattr(git, "run", spy)

    with git.reading():
        assert git.commit_of("main", repo.root) == c0
        with git.reading():
            assert git.commit_of("main", repo.root) == c0
        assert git.commit_of("main", repo.root) == c0
    assert len(calls) == 1

    c1 = repo.commit("b.txt", "1\n", "c1")
    assert git.head(repo.root) == c1


def test_reading_scope_is_thread_safe_when_context_shared(repo: Repo) -> None:
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    c0 = repo.commit("a.txt", "0\n", "c0")
    wt = repo.add_worktree("wt")
    repo.commit("b.txt", "1\n", "c1", cwd=wt)

    with git.reading():
        def query(_: int) -> tuple[str | None, str]:
            return git.commit_of("main", wt), git.merge_base("main", wt)

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(contextvars.copy_context().run, query, i) for i in range(12)]
            results = [f.result() for f in futures]

    assert results == [(c0, c0)] * 12
