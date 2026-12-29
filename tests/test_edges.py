"""git, gh, orca, config and the CLI at their edges: odd names, no prompts, no hangs, odd output."""

import subprocess
import sys

import pytest
from conftest import TASK
from conftest import git as run_git

from swfactory.adapters import git, github, orca
from swfactory.app import workspaces
from swfactory.app.init import config as init_config
from swfactory.cli import dispatch as cli
from swfactory.cli.dispatch import main
from swfactory.core.output import FactoryError
from swfactory.store import config
from swfactory.store.state import TaskStore


def test_git_names_come_back_unquoted(repo):
    (repo.root / "café.txt").write_text("x\n")
    git.commit_paths(["café.txt"], "add café", repo.root)
    assert "café.txt" in git.run(["show", "--name-only", "--format=", "HEAD"], repo.root).splitlines()


def test_git_never_prompts_and_does_not_read_stdin(monkeypatch, repo):
    seen = {}
    real = subprocess.run

    def spy(command, **kwargs):
        seen.update(kwargs)
        return real(command, **kwargs)

    monkeypatch.setattr(git.subprocess, "run", spy)
    git.run(["status"], repo.root)
    assert seen["stdin"] == subprocess.DEVNULL
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"


@pytest.mark.real_fakes
def test_gh_never_prompts_and_does_not_read_stdin(monkeypatch, repo):
    seen = {}

    def spy(command, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(command, 0, "[]", "")

    monkeypatch.setenv("SWFACTORY_GH", sys.executable)
    monkeypatch.setattr(github.subprocess, "run", spy)
    github.pr_for_branch("b", repo.root)
    assert seen["stdin"] == subprocess.DEVNULL
    assert seen["env"]["GH_PROMPT_DISABLED"] == "1"
    assert seen["timeout"] == github.NETWORK_TIMEOUT


def test_a_stalled_push_or_fetch_times_out_with_a_next(monkeypatch, repo):
    seen = []
    real = subprocess.run

    def stall(command, **kwargs):
        if not {"push", "fetch"} & set(command):
            return real(command, **kwargs)
        seen.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(git.subprocess, "run", stall)
    for call in (lambda: git.push_branch("main", repo.root), lambda: git.fetch(repo.root)):
        with pytest.raises(FactoryError) as caught:
            call()
        assert caught.value.code == "git_timeout" and caught.value.next
    assert seen == [git.NETWORK_TIMEOUT] * 2


def test_push_without_origin_is_no_remote(repo):
    run_git("remote", "rename", "origin", "upstream", cwd=repo.root)
    with pytest.raises(FactoryError) as caught:
        git.push_branch("main", repo.root)
    assert caught.value.code == "no_remote" and "git remote add origin" in caught.value.next


@pytest.mark.parametrize("output", ["", "created it", "see https://github.com/o/r/pull/x"])
def test_pr_create_with_odd_output_is_gh_failed(monkeypatch, tmp_path, output):
    monkeypatch.setattr(github, "_gh", lambda args, cwd, timeout=None: output)
    with pytest.raises(FactoryError) as caught:
        github.pr_create("main", "b", "t", "body", tmp_path)
    assert caught.value.code == "gh_failed"


@pytest.mark.real_fakes
def test_orca_argument_too_long_is_orca_failed(monkeypatch, tmp_path):
    def too_long(*args, **kwargs):
        raise OSError(7, "Argument list too long")

    monkeypatch.setenv("SWFACTORY_ORCA", sys.executable)
    monkeypatch.setattr(orca.subprocess, "run", too_long)
    with pytest.raises(FactoryError) as caught:
        orca._exec(["x"], tmp_path)
    assert caught.value.code == "orca_failed"


def test_default_branch_prefers_origin_main_over_the_current_branch(repo):
    run_git("remote", "set-head", "origin", "-d", cwd=repo.root)
    run_git("checkout", "-q", "-b", "feature/x", cwd=repo.root)
    assert init_config._default_branch(repo.root) == "main"
    run_git("branch", "-q", "-m", "master", cwd=repo.root)
    run_git("update-ref", "refs/remotes/origin/master", "refs/remotes/origin/main", cwd=repo.root)
    run_git("update-ref", "-d", "refs/remotes/origin/main", cwd=repo.root)
    assert init_config._default_branch(repo.root) == "master"


def test_config_that_cannot_be_read_is_config_invalid(tmp_path):
    binary = tmp_path / "binary.toml"
    binary.write_bytes(b"\xff\xfe\x00 = ")
    folder = tmp_path / "folder.toml"
    folder.mkdir()
    for path in (binary, folder):
        with pytest.raises(FactoryError) as caught:
            config.load_config(path)
        assert caught.value.code == "config_invalid"


def test_config_with_a_bom_loads(tmp_path):
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xef\xbb\xbf" + b"[agents]\nlead = 'claude'\n")
    assert config.load_config(path)["agents"]["lead"] == "claude"


def test_ctrl_c_ends_with_130(monkeypatch):
    def interrupted(args):
        raise KeyboardInterrupt

    monkeypatch.setitem(cli.HANDLERS, "status", interrupted)
    assert main(["status"]) == 130


def test_a_closed_pipe_is_not_an_error(monkeypatch):
    class Closed:
        def write(self, text):
            raise BrokenPipeError

        def flush(self):
            raise BrokenPipeError

    monkeypatch.setattr(sys, "stdout", Closed())
    assert cli._emit({"ok": True, "data": {}, "warnings": []}, True, 0) == 0


def test_an_interrupted_claim_leaves_no_claim(project, store, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(workspaces, "create", interrupted)
    assert main(["task", "claim", TASK]) == 130
    assert store.read_claim(TASK) is None


@pytest.mark.allow_unknown_record_keys  # writes a made-up key on purpose
def test_a_half_written_event_line_is_kept_apart(tmp_path):
    log_store = TaskStore(tmp_path)
    log_store.update_task(TASK, lambda s: {**s, "counter": 1}, "one")
    with (tmp_path / f"{TASK}.events.jsonl").open("a", encoding="utf-8") as log:
        log.write('{"at": "2026-01-01", "event": "cra')  # a crash mid-write
    log_store.update_task(TASK, lambda s: {**s, "counter": 2}, "two")
    (tmp_path / f"{TASK}.json").unlink()
    assert log_store.read_task(TASK)["counter"] == 2  # rebuilt from the events: the last line parses
