"""`swfactory init --trial`: the setup and the checks, tried in a throwaway Orca workspace."""

import json

import pytest
from conftest import git, worktree_paths

from swfactory import orca, runner, trial
from swfactory.cli import main
from swfactory.output import EXIT_OK, EXIT_PRECONDITION, EXIT_UNAVAILABLE, EXIT_USAGE

PASS = 'python -c "print(1)"'
SLEEP = 'python -c "import time; time.sleep(30)"'


@pytest.fixture
def project(repo, fake_orca, monkeypatch):
    monkeypatch.chdir(repo.root)
    repo.commit("old.txt", "old\n", "add old")
    repo.commit("app.txt", "before\n", "add app")
    repo.commit("moved.txt", "moved\n", "add moved")
    repo.commit(".gitignore", "ignored.txt\n.factory/state/\n", "ignore")
    git("push", "-q", "origin", "main", cwd=repo.root)
    return repo


def configure(repo, checks, verify=""):
    (repo.root / ".factory").mkdir(exist_ok=True)
    lines = "\n".join(f"{name} = {value if value.startswith('{') else json.dumps(value)}"
                      for name, value in checks.items())
    (repo.root / ".factory/config.toml").write_text(f"schema_version = 1\n[checks]\n{lines}\n[verify]\n{verify}\n")


def run_trial(capsys, *extra):
    code = main(["init", "--trial", *extra, "--json"])
    return code, json.loads(capsys.readouterr().out)


def assert_nothing_left(repo, fake_orca):
    assert worktree_paths(repo.root) == {repo.root.resolve()}
    assert git("branch", "--list", "user/*", cwd=repo.root) == ""
    assert not list((fake_orca.state / "workspaces").glob("*"))


def calls(fake_orca, *words):
    return [c for c in fake_orca.calls() if c[:len(words)] == list(words)]


def setup_hook(fake_orca, exit_code):
    fake_orca.state.mkdir(parents=True, exist_ok=True)
    (fake_orca.state / "setup-hook").write_text(str(exit_code))


def test_copies_pending_changes_and_runs_every_check(project, fake_orca, capsys):
    root = project.root
    (root / "app.txt").write_text("after\n")
    (root / "old.txt").unlink()
    git("mv", "moved.txt", "renamed.txt", cwd=root)
    (root / "new dir").mkdir()
    (root / "new dir/file.txt").write_text("new\n")
    (root / "ignored.txt").write_text("secret\n")
    (root / ".factory/state").mkdir(parents=True)
    (root / ".factory/state/x.json").write_text("{}")
    (root / "check.py").write_text(
        "from pathlib import Path\n"
        "assert Path('app.txt').read_text() == 'after\\n'\n"
        "assert Path('new dir/file.txt').exists() and Path('renamed.txt').exists()\n"
        "assert not Path('old.txt').exists() and not Path('moved.txt').exists()\n"
        "assert not Path('ignored.txt').exists() and not Path('.factory/state').exists()\n"
        "assert Path('.factory/config.toml').exists()\n")
    configure(project, {"test": "python check.py", "e2e": f"{{command = {json.dumps(PASS)}, ci = true}}"})

    code, out = run_trial(capsys)

    assert code == EXIT_OK, out
    data = out["data"]
    assert data["passed"] is True, data
    assert data["workspace"].startswith("swfactory-trial-")
    assert data["setup"] == {"status": "none"}
    assert data["ready"] is None
    assert set(data["copied"]) == {".factory/config.toml", "app.txt", "check.py", "moved.txt", "new dir/file.txt",
                                   "old.txt", "renamed.txt"}
    assert data["checks"]["test"]["status"] == "passed" and data["checks"]["test"]["ci"] is False
    assert data["checks"]["e2e"]["status"] == "passed" and data["checks"]["e2e"]["ci"] is True
    assert data["checks"]["test"]["seconds"] >= 0 and data["checks"]["test"]["output"] == ""
    create = calls(fake_orca, "worktree", "create")[0]
    assert create[create.index("--base-branch") + 1] == "main"
    assert "--force" in calls(fake_orca, "worktree", "rm")[0]
    assert "--run-hooks" in calls(fake_orca, "worktree", "rm")[0]
    assert_nothing_left(project, fake_orca)
    assert not (root / ".factory/state/tasks").exists()  # nothing is recorded
    assert (root / "app.txt").read_text() == "after\n"


def test_a_failed_check_is_data_with_a_masked_tail(project, fake_orca, capsys):
    configure(project, {"test": 'python -c "print(\'password=hunter2secret\'); raise SystemExit(1)"', "lint": PASS})
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    checks = out["data"]["checks"]
    assert out["data"]["passed"] is False
    assert (checks["test"]["status"], checks["lint"]["status"]) == ("failed", "passed")
    assert "password=" in checks["test"]["output"] and "hunter2secret" not in str(out)
    assert_nothing_left(project, fake_orca)


@pytest.mark.parametrize(("check", "flags"), [
    (f"{{command = {json.dumps(SLEEP)}, timeout_minutes = 1}}", []),
    (f"{{command = {json.dumps(SLEEP)}, timeout_minutes = 600}}", ["--timeout-minutes", "1"]),
])
def test_a_check_past_its_limit_is_timed_out(project, fake_orca, capsys, monkeypatch, check, flags):
    monkeypatch.setattr(runner, "SECONDS_PER_MINUTE", 1)
    configure(project, {"test": check})
    code, out = run_trial(capsys, *flags)
    assert code == EXIT_OK, out
    result = out["data"]["checks"]["test"]
    assert result["status"] == "timed_out" and result["seconds"] < 20
    assert "timed out after 1 minute" in result["output"] and out["data"]["passed"] is False
    assert_nothing_left(project, fake_orca)


def test_ready_runs_first(project, fake_orca, capsys):
    configure(project, {"test": PASS}, f"ready = {json.dumps(PASS)}")
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    assert out["data"]["ready"]["status"] == "passed" and out["data"]["passed"] is True


def test_a_failing_ready_leaves_the_checks_not_run(project, fake_orca, capsys):
    configure(project, {"test": PASS}, 'ready = "python -c \\"raise SystemExit(1)\\""')
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    assert out["data"]["ready"]["status"] == "failed"
    assert out["data"]["checks"]["test"]["status"] == "not_run"
    assert "not ready" in out["data"]["checks"]["test"]["output"]
    assert out["data"]["passed"] is False
    assert_nothing_left(project, fake_orca)


def test_missing_config_is_an_error_and_creates_nothing(project, fake_orca, capsys):
    code, out = run_trial(capsys)
    assert (code, out["error"]["code"]) == (EXIT_PRECONDITION, "config_missing")
    assert not calls(fake_orca, "worktree", "create")


def test_no_checks_is_an_error(project, fake_orca, capsys):
    configure(project, {})
    code, out = run_trial(capsys)
    assert (code, out["error"]["code"]) == (EXIT_PRECONDITION, "checks_missing")
    assert not calls(fake_orca, "worktree", "create")


def test_a_failed_creation_is_an_error(project, fake_orca, capsys):
    configure(project, {"test": PASS})
    fake_orca.fail("worktree create")
    code, out = run_trial(capsys)
    assert (code, out["error"]["code"]) == (EXIT_UNAVAILABLE, "orca_failed")
    assert_nothing_left(project, fake_orca)


def test_a_creation_that_fails_half_way_is_removed(project, fake_orca, capsys, monkeypatch):
    configure(project, {"test": PASS})
    real = orca.create_workspace

    def half(name, base, main_checkout):
        real(name, base, main_checkout)
        raise orca.OrcaError("orca worktree create did not answer in 120s")

    monkeypatch.setattr(orca, "create_workspace", half)
    code, out = run_trial(capsys)
    assert (code, out["error"]["code"]) == (EXIT_UNAVAILABLE, "orca_failed")
    assert_nothing_left(project, fake_orca)


def test_an_interrupted_trial_removes_the_workspace(project, fake_orca, capsys, monkeypatch):
    configure(project, {"test": PASS})

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "run", interrupted)
    assert main(["init", "--trial", "--json"]) == 130  # Ctrl-C: the cleanup still ran
    assert_nothing_left(project, fake_orca)


def test_a_failing_archive_hook_is_waived(project, fake_orca, capsys):
    configure(project, {"test": PASS})
    fake_orca.state.mkdir(parents=True, exist_ok=True)
    (fake_orca.state / "archive-hook-fails").write_text("dropdb: refused")
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    assert any("archive hook" in w for w in out["warnings"])
    assert_nothing_left(project, fake_orca)


def test_a_removal_that_fails_is_a_warning(project, fake_orca, capsys):
    configure(project, {"test": PASS})
    fake_orca.fail("worktree rm", code="worktree_remove_failed")
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    assert any(out["data"]["workspace"] in w and "not removed" in w for w in out["warnings"])


def test_a_pending_orca_yaml_is_warned_about(project, fake_orca, capsys):
    configure(project, {"test": PASS})
    (project.root / "orca.yaml").write_text("scripts:\n  setup: echo hi\n")
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    assert any("orca.yaml" in w and "committed" in w for w in out["warnings"])


@pytest.mark.parametrize(("exit_code", "status"), [(0, "ran"), (3, "failed")])
def test_the_setup_hook_reports_how_it_ended(project, fake_orca, capsys, exit_code, status):
    configure(project, {"test": PASS})
    setup_hook(fake_orca, exit_code)
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    setup = out["data"]["setup"]
    assert setup["status"] == status and out["data"]["passed"] is (status == "ran")
    if status == "failed":
        assert "installing dependencies" in setup["output"]
        assert "hunter2secret" not in str(out) and "swfactory-setup" not in setup["output"]
    else:
        assert "output" not in setup
    assert out["data"]["checks"]["test"]["status"] == "passed"
    assert len(calls(fake_orca, "terminal", "send")) == 1


def test_a_setup_that_cannot_be_followed_is_unknown(project, fake_orca, capsys, monkeypatch):
    configure(project, {"test": PASS})
    setup_hook(fake_orca, 0)
    fake_orca.fail("terminal list")
    monkeypatch.setattr(trial, "TERMINAL_WAIT_SECONDS", 0.2)
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    assert out["data"]["setup"] == {"status": "unknown"}
    assert any("setup" in w for w in out["warnings"])


def test_a_setup_past_its_limit_failed(project, fake_orca, capsys, monkeypatch):
    configure(project, {"test": PASS})
    setup_hook(fake_orca, "never")
    monkeypatch.setattr(trial, "SECONDS_PER_MINUTE", 0.2)
    code, out = run_trial(capsys, "--timeout-minutes", "1")
    assert code == EXIT_OK, out
    assert out["data"]["setup"]["status"] == "failed"
    assert "did not finish" in out["data"]["setup"]["output"]


@pytest.mark.parametrize("argv", [
    ["init", "--plan", "--timeout-minutes", "1"], ["init", "--trial", "--timeout-minutes", "0"],
    ["init", "--trial", "--plan"],
])
def test_flag_usage(project, capsys, argv):
    code = main([*argv, "--json", *([] if argv[:2] == ("task", "review") else ["--full"])])
    assert (code, json.loads(capsys.readouterr().out)["error"]["code"]) == (EXIT_USAGE, "usage_error")
