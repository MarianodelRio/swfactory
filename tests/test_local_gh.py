"""The local `gh` stand-in of the maintainer kit (scripts/dev/local_gh.py)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import Repo, git

from swfactory.adapters import github

pytestmark = pytest.mark.platform

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "dev" / "local_gh.py"
# Passes only where `ok.txt` is committed, so it shows the checks run on the PR head.
CONFIG = 'schema_version = 1\n[checks]\nfile = "git cat-file -e HEAD:ok.txt"\n'


@pytest.fixture
def gh(repo: Repo, tmp_path: Path):
    env = {**os.environ, "SWFACTORY_LOCAL_GH_DIR": str(tmp_path / "gh-state")}

    def call(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=repo.root, env=env,
                              capture_output=True, text=True)

    return call


def open_pr(repo: Repo, gh, files: list[str], config: str = CONFIG) -> str:
    """A PR of a new branch that adds `files`; its head commit."""
    repo.commit(".factory/config.toml", config, "config")
    git("push", "-q", "origin", "main", cwd=repo.root)
    worktree = repo.add_worktree("work")
    for name in files:
        head = repo.commit(name, "x\n", f"add {name}", cwd=worktree)
    git("push", "-q", "origin", "work", cwd=repo.root)
    created = gh("pr", "create", "--base", "main", "--head", "work", "--title", "Add it", "--body", "b")
    assert created.returncode == 0, created.stderr
    assert created.stdout.strip() == "https://local.invalid/pull/1"
    return head


def finished_checks(gh) -> tuple[int, list[dict[str, str]]]:
    deadline = time.monotonic() + 20
    while (done := gh("pr", "checks", "1", "--json", "name,bucket")).returncode == 8:
        assert time.monotonic() < deadline, "the checks never finished"
        time.sleep(0.2)
    return done.returncode, json.loads(done.stdout)


def view(gh) -> dict[str, str]:
    done = gh("pr", "view", "1", "--json", "state,mergedAt,headRefOid")
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_create_records_the_pr_and_reads_its_head_from_the_remote(repo: Repo, gh) -> None:
    head = open_pr(repo, gh, ["ok.txt"])
    assert view(gh) == {"state": "OPEN", "mergedAt": None, "headRefOid": head}
    listed = json.loads(gh("pr", "list", "--head", "work", "--json", "number,url").stdout)
    assert [pr["number"] for pr in listed] == [1]


@pytest.mark.parametrize(("name", "code", "bucket"), [("ok.txt", 0, "pass"), ("other.txt", 1, "fail")])
def test_checks_run_the_configured_commands_on_the_head(repo: Repo, gh, name: str, code: int,
                                                        bucket: str) -> None:
    open_pr(repo, gh, [name])
    exit_code, checks = finished_checks(gh)
    assert (exit_code, [(c["name"], c["bucket"]) for c in checks]) == (code, [("file", bucket)])


def test_checks_that_cannot_run_fail_instead_of_staying_pending(repo: Repo, gh) -> None:
    open_pr(repo, gh, ["ok.txt"], config="[checks\n")
    exit_code, checks = finished_checks(gh)
    assert (exit_code, [c["bucket"] for c in checks]) == (1, ["fail"])


@pytest.mark.parametrize(("method", "parents"), [("--merge", 2), ("--squash", 1)])
def test_merge_updates_the_bare_remote(repo: Repo, gh, method: str, parents: int) -> None:
    head = open_pr(repo, gh, ["ok.txt"])
    refused = gh("pr", "merge", "1", method, "--match-head-commit", "0" * 40)
    assert refused.returncode == 1 and "Head branch was modified" in refused.stderr
    merged = gh("pr", "merge", "1", method, "--match-head-commit", head)
    assert merged.returncode == 0, merged.stderr
    assert git("show", "main:ok.txt", cwd=repo.remote) == "x"
    assert len(git("log", "-1", "--format=%P", "main", cwd=repo.remote).split()) == parents
    assert view(gh)["state"] == "MERGED"


def test_what_needs_github_is_not_available(gh) -> None:
    assert gh("repo", "view", "--json", "nameWithOwner").returncode == 1
    scanning = gh("api", "repos/{owner}/{repo}/code-scanning/default-setup")
    assert scanning.returncode == 1 and "HTTP 404" in scanning.stderr


def test_failed_check_serves_its_log_via_run_view(repo: Repo, gh) -> None:
    open_pr(repo, gh, ["other.txt"])
    exit_code, checks = finished_checks(gh)
    assert exit_code == 1
    link = checks[0]["link"]
    assert re.fullmatch(r"https://local\.invalid/actions/runs/1/job/\d+", link)
    job_id = link.rsplit("/", 1)[-1]
    log = gh("run", "view", "--job", job_id, "--log-failed")
    assert log.returncode == 0, log.stderr
    assert "ok.txt" in log.stdout


def test_run_view_refuses_invalid_unknown_and_outside_jobs(gh, tmp_path: Path) -> None:
    assert gh("run", "view", "--job", "abc", "--log-failed").returncode == 1
    assert gh("run", "view", "--job", "123").returncode == 1
    assert gh("run", "view", "--job", "999999", "--log-failed").returncode == 1

    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n", encoding="utf-8")
    checks_dir = tmp_path / "gh-state" / "checks"
    checks_dir.mkdir(parents=True, exist_ok=True)
    uri = outside.as_uri()
    (checks_dir / "deadbeef.json").write_text(
        json.dumps([{"name": "leak", "bucket": "fail", "link": uri, "workflow": "local"}]),
        encoding="utf-8",
    )
    job_id = str(int(hashlib.sha256(uri.encode()).hexdigest()[:15], 16))
    assert gh("run", "view", "--job", job_id, "--log-failed").returncode == 1


def test_github_failed_job_logs_reads_from_local_gh(
    repo: Repo, gh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_pr(repo, gh, ["other.txt"])
    exit_code, _ = finished_checks(gh)
    assert exit_code == 1
    monkeypatch.setenv("SWFACTORY_GH", json.dumps([sys.executable, str(SCRIPT)]))
    monkeypatch.setenv("SWFACTORY_LOCAL_GH_DIR", str(tmp_path / "gh-state"))
    logs = github.failed_job_logs(1, repo.root)
    assert len(logs) == 1
    assert logs[0]["name"] == "file"
    assert re.fullmatch(r"https://local\.invalid/actions/runs/1/job/\d+", logs[0]["url"])
    assert "ok.txt" in logs[0]["tail"]
