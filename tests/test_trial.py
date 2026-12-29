"""`swfactory init --trial`: the setup and the checks, tried in a throwaway workspace (no Orca needed)."""

import json
import sys

import pytest
from conftest import git, worktree_paths

from swfactory.adapters import runner
from swfactory.app import workspaces
from swfactory.app.init import trial
from swfactory.cli.dispatch import main
from swfactory.core.output import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_PRECONDITION,
    EXIT_UNAVAILABLE,
    EXIT_USAGE,
    FactoryError,
)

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


def assert_nothing_left(repo, fake_orca=None):
    assert worktree_paths(repo.root) == {repo.root.resolve()}
    assert git("branch", "--list", "swfactory-trial-*", cwd=repo.root) == ""
    folder = repo.root.parent / "project-worktrees"
    assert not folder.exists() or not list(folder.glob("*"))


def record(repo):
    return repo.root / ".factory/state/init-trial.json"


def trial_warnings(capsys):
    code = main(["doctor", "--json", "--full"])
    out = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK, out
    return [w for w in out["data"]["warnings"] if "swfactory init --trial" in w]


def calls(fake_orca, *words):
    return [c for c in fake_orca.calls() if c[:len(words)] == list(words)]


def hook(tmp_path, repo, kind, body):
    """Configure `[workspace] <kind>` as a Python script (the same text works in `sh` and `cmd.exe`)."""
    file = tmp_path / f"{kind}.py"
    file.write_text(body)
    command = f'"{sys.executable}" "{file}"'
    config = repo.root / ".factory/config.toml"
    config.write_text(config.read_text() + f"\n[workspace]\n{kind} = {json.dumps(command)}\n")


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
    assert data["branch"] == "main"
    assert data["commit"] == git("rev-parse", "main", cwd=root)
    assert data["workspace"].startswith("swfactory-trial-")
    assert data["setup"] == {"status": "none"}
    assert data["ready"] is None
    assert set(data["copied"]) == {".factory/config.toml", "app.txt", "check.py", "moved.txt", "new dir/file.txt",
                                   "old.txt", "renamed.txt"}
    assert data["checks"]["test"]["status"] == "passed" and data["checks"]["test"]["ci"] is False
    assert data["checks"]["e2e"]["status"] == "passed" and data["checks"]["e2e"]["ci"] is True
    assert data["checks"]["test"]["seconds"] >= 0 and data["checks"]["test"]["output"] == ""
    assert fake_orca.calls() == []  # Orca is not asked for anything
    assert_nothing_left(project, fake_orca)
    assert not (root / ".factory/state/tasks").exists()  # no task state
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
    assert not (project.root.parent / "project-worktrees").exists()


def test_no_checks_is_an_error(project, fake_orca, capsys):
    configure(project, {})
    code, out = run_trial(capsys)
    assert (code, out["error"]["code"]) == (EXIT_PRECONDITION, "checks_missing")
    assert not (project.root.parent / "project-worktrees").exists()


def test_a_failed_creation_is_an_error(project, fake_orca, capsys, monkeypatch):
    configure(project, {"test": PASS})

    def refuse(*args, **kwargs):
        raise FactoryError("git_failed", "git worktree add failed: disk full", EXIT_ERROR)

    monkeypatch.setattr(workspaces, "create", refuse)
    code, out = run_trial(capsys)
    assert (code, out["error"]["code"]) == (EXIT_ERROR, "git_failed")
    assert_nothing_left(project, fake_orca)


def test_a_creation_that_fails_half_way_is_removed(project, fake_orca, capsys, monkeypatch):
    configure(project, {"test": PASS})
    real = workspaces.create

    def half(name, base, main_checkout, cfg):
        real(name, base, main_checkout, cfg)
        raise FactoryError("git_timeout", "git did not answer", EXIT_UNAVAILABLE)

    monkeypatch.setattr(workspaces, "create", half)
    code, out = run_trial(capsys)
    assert (code, out["error"]["code"]) == (EXIT_UNAVAILABLE, "git_timeout")
    assert_nothing_left(project, fake_orca)


def test_an_interrupted_trial_removes_the_workspace(project, fake_orca, capsys, monkeypatch):
    configure(project, {"test": PASS})

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "run", interrupted)
    assert main(["init", "--trial", "--json"]) == 130  # Ctrl-C: the cleanup still ran
    assert_nothing_left(project, fake_orca)


def test_a_failing_archive_hook_is_waived(project, fake_orca, capsys, tmp_path):
    configure(project, {"test": PASS})
    hook(tmp_path, project, "archive", "import sys\nsys.exit(1)\n")
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    assert any("archive hook" in w for w in out["warnings"])
    assert_nothing_left(project, fake_orca)


def test_a_removal_that_fails_is_a_warning(project, fake_orca, capsys, monkeypatch):
    configure(project, {"test": PASS})

    def refuse(*args, **kwargs):
        raise FactoryError("git_failed", "cannot remove", EXIT_ERROR)

    monkeypatch.setattr(workspaces, "remove", refuse)
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    assert any(out["data"]["workspace"] in w and "not removed" in w for w in out["warnings"])


def test_an_uncommitted_orca_yaml_is_used_by_the_trial(project, fake_orca, capsys, tmp_path):
    configure(project, {"test": PASS})
    marker = tmp_path / "ran"
    file = tmp_path / "s.py"
    file.write_text(f"open({str(marker)!r}, 'w').write('1')\n")
    command = f'"{sys.executable}" "{file}"'
    (project.root / "orca.yaml").write_text(f"scripts:\n  setup: {json.dumps(command)}\n")
    code, out = run_trial(capsys)
    assert code == EXIT_OK and out["data"]["setup"] == {"status": "ran"}, out
    assert marker.exists()


@pytest.mark.parametrize(("exit_code", "status"), [(0, "ran"), (3, "failed")])
def test_the_setup_hook_reports_how_it_ended(project, fake_orca, capsys, tmp_path, exit_code, status):
    configure(project, {"test": PASS})
    hook(tmp_path, project, "setup", f"import sys\nprint('installing dependencies')\n"
                                     f"print('password=hunter2secret')\nsys.exit({exit_code})\n")
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    setup = out["data"]["setup"]
    assert setup["status"] == status and out["data"]["passed"] is (status == "ran")
    if status == "failed":
        assert "installing dependencies" in setup["output"]
        assert "hunter2secret" not in str(out)
    else:
        assert "output" not in setup
    assert out["data"]["checks"]["test"]["status"] == "passed"
    assert_nothing_left(project, fake_orca)


def test_the_setup_hook_runs_before_the_changes_are_copied(project, fake_orca, capsys, tmp_path):
    configure(project, {"test": PASS})
    (project.root / "app.txt").write_text("changed\n")
    seen = tmp_path / "seen"
    hook(tmp_path, project, "setup", f"print(open('app.txt').read().strip(), file=open({str(seen)!r}, 'w'))\n")
    code, out = run_trial(capsys)
    assert code == EXIT_OK and out["data"]["setup"]["status"] == "ran", out
    assert seen.read_text().strip() == "before"


def test_a_setup_past_its_limit_failed(project, fake_orca, capsys, monkeypatch, tmp_path):
    configure(project, {"test": PASS})
    hook(tmp_path, project, "setup", "import time\ntime.sleep(60)\n")
    monkeypatch.setattr(trial, "SECONDS_PER_MINUTE", 0.5)
    code, out = run_trial(capsys, "--timeout-minutes", "1")
    assert code == EXIT_OK, out
    assert out["data"]["setup"]["status"] == "failed"
    assert "did not finish" in out["data"]["setup"]["output"]
    assert_nothing_left(project, fake_orca)


@pytest.mark.parametrize("argv", [
    ["init", "--plan", "--timeout-minutes", "1"], ["init", "--trial", "--timeout-minutes", "0"],
    ["init", "--trial", "--plan"],
])
def test_flag_usage(project, capsys, argv):
    code = main([*argv, "--json", *([] if argv[:2] == ("task", "review") else ["--full"])])
    assert (code, json.loads(capsys.readouterr().out)["error"]["code"]) == (EXIT_USAGE, "usage_error")


def test_trial_from_linked_worktree_uses_its_head_config_and_changes(project, fake_orca, capsys, monkeypatch, tmp_path):
    # Main checkout has an old config that would fail, plus an untracked .env to copy.
    configure(project, {"test": 'python -c "raise SystemExit(1)"'})
    project.commit(".factory/config.toml", (project.root / ".factory/config.toml").read_text(), "old config")
    (project.root / ".env").write_text("SECRET=1\n")

    wt = project.add_worktree("feat-trial")
    wt_head = project.commit("feature.txt", "from-wt\n", "feature commit", cwd=wt)
    (wt / ".factory").mkdir(exist_ok=True)
    env_seen = tmp_path / "env_root"
    hook_script = tmp_path / "wt_setup.py"
    hook_script.write_text(
        f"import os\nopen({str(env_seen)!r}, 'w').write(os.environ['SWFACTORY_ROOT_PATH'])\n")
    setup_cmd = f'"{sys.executable}" "{hook_script}"'
    (wt / ".factory/config.toml").write_text(
        "schema_version = 1\n"
        "[workspace]\n"
        'copy = [".env"]\n'
        f"setup = {json.dumps(setup_cmd)}\n"
        "[checks]\n"
        'test = "python wt_check.py"\n'
    )
    (wt / "wt_check.py").write_text(
        "from pathlib import Path\n"
        "assert Path('feature.txt').read_text() == 'from-wt\\n'\n"
        "assert Path('wt_dirty.txt').read_text() == 'dirty\\n'\n"
        "assert Path('.env').read_text() == 'SECRET=1\\n'\n"
    )
    (wt / "wt_dirty.txt").write_text("dirty\n")

    monkeypatch.chdir(wt)
    code, out = run_trial(capsys)

    assert code == EXIT_OK, out
    data = out["data"]
    assert data["passed"] is True, data
    assert data["branch"] == "feat-trial"
    assert data["commit"] == wt_head
    assert out["warnings"] == []
    assert set(data["copied"]) == {".factory/config.toml", "wt_check.py", "wt_dirty.txt"}
    assert env_seen.read_text() == str(project.root.resolve())
    assert worktree_paths(project.root) == {project.root.resolve(), wt.resolve()}
    assert git("branch", "--list", "swfactory-trial-*", cwd=project.root) == ""
    folder = project.root.parent / "project-worktrees"
    assert not folder.exists() or not list(folder.glob("*"))


def test_main_checkout_off_base_branch_still_warns_and_tests_base(project, fake_orca, capsys):
    base_commit = git("rev-parse", "main", cwd=project.root)
    configure(project, {"test": PASS})
    git("checkout", "-q", "-b", "other", cwd=project.root)
    project.commit("other.txt", "x\n", "on other")

    code, out = run_trial(capsys)

    assert code == EXIT_OK, out
    assert out["data"]["branch"] == "main"
    assert out["data"]["commit"] == base_commit
    assert any("main checkout is on other, not main" in w for w in out["warnings"])
    assert_nothing_left(project, fake_orca)


def test_human_output_shows_branch_and_commit(project, fake_orca, capsys):
    configure(project, {"test": PASS})
    code = main(["init", "--trial"])
    out = capsys.readouterr().out
    assert code == EXIT_OK, out
    assert "branch: main" in out
    assert f"commit: {git('rev-parse', 'main', cwd=project.root)}" in out


def test_measures_cpu_and_memory_with_fake_reader(project, fake_orca, capsys, monkeypatch, tmp_path):
    polled = tmp_path / "polled"
    calls = 0

    def fake_reader():
        nonlocal calls
        calls += 1
        if calls == 1:
            return (100, 1000, 8192 * 1024, 4096 * 1024)
        if calls == 2:
            polled.write_text("1", encoding="utf-8")
            return (250, 1200, 8192 * 1024, 3072 * 1024)
        return (300, 1400, 8192 * 1024, 3584 * 1024)

    wait_py = tmp_path / "wait_poll.py"
    wait_py.write_text(
        f"import pathlib, time\n"
        f"p = pathlib.Path({str(polled)!r})\n"
        f"deadline = time.monotonic() + 10\n"
        f"while not p.exists() and time.monotonic() < deadline:\n"
        f"    time.sleep(0.005)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(trial, "SAMPLE_INTERVAL", 0.01)
    monkeypatch.setattr(trial, "_read_proc", fake_reader)
    monkeypatch.setattr(trial.os, "cpu_count", lambda: 4)
    configure(project, {"test": f'"{sys.executable}" "{wait_py}"'})

    code, out = run_trial(capsys)

    assert code == EXIT_OK, out
    check = out["data"]["checks"]["test"]
    assert check["status"] == "passed"
    assert calls >= 3
    assert check["busy_cores"] == 2.0
    assert check["peak_memory_mb"] == 1024.0


def test_resource_measurements_are_none_off_linux(project, fake_orca, capsys, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(trial.sys, "platform", "win32")
        assert trial._read_proc() is None
    with monkeypatch.context() as m:
        m.setattr(trial.sys, "platform", "darwin")
        assert trial._read_proc() is None

    monkeypatch.setattr(trial, "_on_linux", lambda: False)
    configure(project, {"test": PASS})

    code, out = run_trial(capsys)

    assert code == EXIT_OK, out
    check = out["data"]["checks"]["test"]
    assert check["busy_cores"] is None
    assert check["peak_memory_mb"] is None


def test_resource_measurements_are_none_when_unreadable(project, fake_orca, capsys, monkeypatch):
    monkeypatch.setattr(trial, "_read_proc", lambda: None)
    configure(project, {"test": PASS})

    code, out = run_trial(capsys)

    assert code == EXIT_OK, out
    check = out["data"]["checks"]["test"]
    assert check["busy_cores"] is None
    assert check["peak_memory_mb"] is None


@pytest.mark.parametrize(("command", "result"), [(PASS, "passed"), ('python -c "raise SystemExit(1)"', "failed")])
def test_the_result_is_recorded_without_output(project, fake_orca, capsys, command, result):
    noisy = 'python -c "print(\'noise-from-check\'); raise SystemExit(1)"'
    configure(project, {"test": command, "token": PASS, "noisy": noisy})
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    text = record(project).read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["schema_version"] == 1 and data["at"] and data["digest"]
    assert data["setup"] == "none" and data["ready"] is None
    assert [(c["name"], c["status"]) for c in data["checks"]] == [("test", result), ("token", "passed"),
                                                                 ("noisy", "failed")]
    assert "noise-from-check" not in text


def test_an_interrupted_trial_records_nothing(project, fake_orca, capsys, monkeypatch):
    configure(project, {"test": PASS})

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "run", interrupted)
    assert main(["init", "--trial", "--json"]) == 130
    assert not record(project).exists()


def test_a_trial_from_a_linked_worktree_is_recorded_in_the_main_checkout(project, fake_orca, capsys, monkeypatch):
    wt = project.add_worktree("feat-record")
    (wt / ".factory").mkdir()
    (wt / ".factory/config.toml").write_text(f"schema_version = 1\n[checks]\ntest = {json.dumps(PASS)}\n")
    monkeypatch.chdir(wt)
    code, out = run_trial(capsys)
    assert code == EXIT_OK, out
    assert record(project).exists()
    assert not (wt / ".factory/state/init-trial.json").exists()


def test_doctor_warns_until_the_checks_pass_in_a_trial(project, fake_orca, fake_gh, capsys):
    configure(project, {"test": PASS})
    [warning] = trial_warnings(capsys)
    assert "never tried" in warning
    assert run_trial(capsys)[0] == EXIT_OK
    assert trial_warnings(capsys) == []


def test_doctor_names_what_failed_in_the_last_trial(project, fake_orca, fake_gh, capsys):
    configure(project, {"test": 'python -c "raise SystemExit(1)"', "lint": PASS})
    run_trial(capsys)
    [warning] = trial_warnings(capsys)
    assert "failed in the last trial (test)" in warning


@pytest.mark.parametrize(("kind", "named"), [("setup", "the setup hook"), ("ready", "`[verify] ready`")])
def test_doctor_names_a_failed_setup_or_ready(project, fake_orca, fake_gh, capsys, tmp_path, kind, named):
    fail = 'python -c "raise SystemExit(1)"'
    configure(project, {"test": PASS}, f"ready = {json.dumps(fail)}" if kind == "ready" else "")
    if kind == "setup":
        hook(tmp_path, project, "setup", "import sys\nsys.exit(1)\n")
    run_trial(capsys)
    [warning] = trial_warnings(capsys)
    assert f"failed in the last trial ({named})" in warning


@pytest.mark.parametrize("change", [
    {"checks": {"test": 'python -c "print(2)"'}},
    {"checks": {"test": f"{{command = {json.dumps(PASS)}, cwd = 'sub'}}"}},
    {"checks": {"test": PASS, "lint": PASS}},
    {"checks": {"test": PASS}, "verify": f"ready = {json.dumps(PASS)}"},
    {"checks": {"test": PASS}, "extra": f"[workspace]\nsetup = {json.dumps(PASS)}\n"},
])
def test_doctor_warns_when_what_was_tried_changed(project, fake_orca, fake_gh, capsys, change):
    configure(project, {"test": PASS})
    run_trial(capsys)
    configure(project, change["checks"], change.get("verify", ""))
    with (project.root / ".factory/config.toml").open("a") as file:
        file.write(change.get("extra", ""))
    [warning] = trial_warnings(capsys)
    assert "changed since the last trial" in warning


def test_ci_and_time_limits_do_not_ask_for_a_new_trial(project, fake_orca, fake_gh, capsys):
    configure(project, {"test": PASS})
    run_trial(capsys)
    configure(project, {"test": f"{{command = {json.dumps(PASS)}, ci = true, timeout_minutes = 5}}"},
              "timeout_minutes = 9")
    assert trial_warnings(capsys) == []


@pytest.mark.parametrize("content", ["not json", "[]", '{"schema_version": 1}', '{"schema_version": 99}'])
def test_a_corrupt_record_counts_as_never_tried(project, fake_orca, fake_gh, capsys, content):
    configure(project, {"test": PASS})
    record(project).parent.mkdir(parents=True)
    record(project).write_text(content, encoding="utf-8")
    [warning] = trial_warnings(capsys)
    assert "never tried" in warning
