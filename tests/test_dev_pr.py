"""Tests for `scripts/dev.py pr`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import Repo, git
from test_dev_script import DevEnv, _setup_repo_files

pytestmark = pytest.mark.platform


@pytest.fixture
def dev_env(tmp_path: Path, repo: Repo) -> DevEnv:
    _setup_repo_files(repo)
    return DevEnv(tmp_path, repo)


def test_pr_refuses_bad_title_before_commit(dev_env: DevEnv, tmp_path: Path) -> None:
    wt = dev_env.repo.add_worktree("feat/42-demo")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    body = tmp_path / "body.md"
    body.write_text("Closes #42\n", encoding="utf-8")
    before_head = git("rev-parse", "HEAD", cwd=wt)

    res = dev_env.run("pr", str(wt), "--title", "Bad title without type", "--body", str(body))
    assert res.returncode == 1
    assert "pull request title" in res.stderr.lower()
    assert git("rev-parse", "HEAD", cwd=wt) == before_head
    assert git("status", "--porcelain", cwd=wt) != ""
    assert not dev_env.gh_calls()


def test_pr_commits_with_trailers_pushes_and_creates_pr(dev_env: DevEnv, tmp_path: Path) -> None:
    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[git]\ntrailers = ["Co-Authored-By: Helper <helper@example.com>"]\n',
        encoding="utf-8",
    )
    wt = dev_env.repo.add_worktree("feat/42-demo")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    body = tmp_path / "body.md"
    body.write_text("Closes #42\n", encoding="utf-8")

    res = dev_env.run(
        "pr", str(wt),
        "--title", "feat(cli): add demo",
        "--body", str(body),
        "--assisted-by", "TestTool (test-model)",
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "1"
    msg = git("log", "-1", "--pretty=%B", cwd=wt)
    assert "feat(cli): add demo" in msg
    assert "Assisted-by: TestTool (test-model)" in msg
    assert "Co-Authored-By: Helper <helper@example.com>" in msg


def test_pr_skips_commit_when_clean(dev_env: DevEnv, tmp_path: Path) -> None:
    wt = dev_env.repo.add_worktree("feat/43-clean")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    git("add", "-A", cwd=wt)
    git("commit", "-m", "feat: already committed", cwd=wt)
    before_head = git("rev-parse", "HEAD", cwd=wt)
    body = tmp_path / "body.md"
    body.write_text("Closes #43\n", encoding="utf-8")

    res = dev_env.run("pr", str(wt), "--title", "feat(cli): clean tree", "--body", str(body))
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "1"
    assert git("rev-parse", "HEAD", cwd=wt) == before_head


def test_pr_stops_on_commit_failure(dev_env: DevEnv, tmp_path: Path) -> None:
    wt = dev_env.repo.add_worktree("feat/44-hook")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    hook = dev_env.repo.root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    body = tmp_path / "body.md"
    body.write_text("Closes #44\n", encoding="utf-8")

    res = dev_env.run("pr", str(wt), "--title", "feat(cli): hook fail", "--body", str(body))
    assert res.returncode == 1
    assert not dev_env.gh_calls()


def test_pr_returns_existing_pr_number(dev_env: DevEnv, tmp_path: Path) -> None:
    wt = dev_env.repo.add_worktree("feat/45-existing")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    body = tmp_path / "body.md"
    body.write_text("Closes #45\n", encoding="utf-8")

    first = dev_env.run("pr", str(wt), "--title", "feat(cli): existing", "--body", str(body))
    assert first.returncode == 0, first.stderr
    assert first.stdout.strip() == "1"

    (wt / "hello.txt").write_text("updated\n", encoding="utf-8")
    second = dev_env.run("pr", str(wt), "--title", "feat(cli): existing", "--body", str(body))
    assert second.returncode == 0, second.stderr
    assert second.stdout.strip() == "1"
    create_calls = [c for c in dev_env.gh_calls() if c[:2] == ["pr", "create"]]
    assert len(create_calls) == 1


def test_pr_parses_number_from_pull_url_and_fails_when_missing(
    dev_env: DevEnv, tmp_path: Path
) -> None:
    wt = dev_env.repo.add_worktree("feat/46-parse")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    body = tmp_path / "body.md"
    body.write_text("Closes #46\n", encoding="utf-8")

    dev_env.gh_script.write_text(
        "import sys\n"
        "if sys.argv[1:3] == ['pr', 'list']:\n"
        "    print('[]')\n"
        "    sys.exit(0)\n"
        "if sys.argv[1:3] == ['pr', 'create']:\n"
        "    print('https://github.com/example/repo/pull/77')\n"
        "    print('warning: trailing line')\n"
        "    sys.exit(0)\n",
        encoding="utf-8",
    )
    res = dev_env.run("pr", str(wt), "--title", "feat(cli): parse url", "--body", str(body))
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "77"

    dev_env.gh_script.write_text(
        "import sys\n"
        "if sys.argv[1:3] == ['pr', 'list']:\n"
        "    print('[]')\n"
        "    sys.exit(0)\n"
        "if sys.argv[1:3] == ['pr', 'create']:\n"
        "    print('unexpected output without url')\n"
        "    sys.exit(0)\n",
        encoding="utf-8",
    )
    res2 = dev_env.run("pr", str(wt), "--title", "feat(cli): parse url", "--body", str(body))
    assert res2.returncode == 1
    assert "pr number" in res2.stderr.lower()


def test_pr_builds_body_from_report_and_fails_when_missing(dev_env: DevEnv) -> None:
    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[git]\ntrailers = ["Co-Authored-By: Helper <helper@example.com>"]\n',
        encoding="utf-8",
    )
    wt = dev_env.repo.add_worktree("feat/47-report")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")

    missing = dev_env.run("pr", str(wt), "--title", "feat(cli): from report")
    assert missing.returncode == 1
    assert "report.md" in missing.stderr
    assert not dev_env.gh_calls()

    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "report.md").write_text(
        "## What and why\n\nImplement the thing.\n\n"
        "## Evidence per criterion\n\n| Criterion | Proven by | Result |\n|---|---|---|\n| Works | pytest | pass |\n\n"
        "## Notes\n\nNone.\n",
        encoding="utf-8",
    )
    res = dev_env.run(
        "pr", str(wt),
        "--title", "feat(cli): from report",
        "--assisted-by", "TestTool (test-model)",
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "1"
    prs = json.loads((dev_env.gh_dir / "prs.json").read_text(encoding="utf-8"))
    body = prs[0]["body"]
    assert "## What and why" in body
    assert "Implement the thing." in body
    assert "Closes #47" in body
    assert "## How it was verified" in body
    assert "| Works | pytest | pass |" in body
    assert "## AI disclosure" in body
    assert "Assisted-by: TestTool (test-model)" in body
    assert "Co-Authored-By: Helper <helper@example.com>" in body
