"""Workspaces created by swfactory with Git: location, copy, base branch, hooks and the setup in the launcher."""

import json
import sys
from pathlib import Path

import pytest
from conftest import TASK, cli, git, worktree_paths

from swfactory.app import workspaces
from swfactory.core.output import FactoryError
from swfactory.store import config, runs

NAME = "chg-0001-01-example"


def cfg(**workspace):
    return {"workspace": {"copy": [], **workspace}, "git": {}}


def script(folder: Path, body: str) -> str:
    """A hook command that runs a Python script: the same text works in `sh` and in `cmd.exe`."""
    file = folder / "hook.py"
    file.write_text(body)
    return f'"{sys.executable}" "{file}"'


def test_create_makes_a_worktree_in_the_sibling_folder(repo):
    made = workspaces.create(NAME, "origin/main", repo.root, cfg())
    path = Path(made["path"])
    assert path == repo.root.parent.resolve() / "project-worktrees" / NAME
    assert made["branch"] == NAME
    assert path in worktree_paths(repo.root)
    assert git("branch", "--show-current", cwd=path) == NAME
    assert workspaces.exists(path)


def test_the_root_can_be_relative_to_the_checkout_or_absolute(repo, tmp_path):
    relative = workspaces.create("a", "main", repo.root, cfg(root="../elsewhere"))
    assert Path(relative["path"]) == (repo.root.parent / "elsewhere").resolve() / "a"
    absolute = workspaces.create("b", "main", repo.root, cfg(root=str(tmp_path / "abs")))
    assert Path(absolute["path"]) == (tmp_path / "abs").resolve() / "b"


def test_a_folder_that_exists_is_refused(repo):
    workspaces.create(NAME, "main", repo.root, cfg())
    with pytest.raises(FactoryError) as exc:
        workspaces.create(NAME, "main", repo.root, cfg())
    assert exc.value.code == "workspace_exists"


def test_remove_refuses_uncommitted_files_unless_forced(repo):
    path = Path(workspaces.create(NAME, "main", repo.root, cfg())["path"])
    (path / "new.txt").write_text("x")
    with pytest.raises(FactoryError):
        workspaces.remove(path, repo.root)
    assert workspaces.exists(path)
    workspaces.remove(path, repo.root, force=True)
    assert not path.exists() and path not in worktree_paths(repo.root)
    assert not workspaces.exists(path)


def test_remove_forgets_a_folder_deleted_by_hand(repo):
    import shutil

    path = Path(workspaces.create(NAME, "main", repo.root, cfg())["path"])
    shutil.rmtree(path, ignore_errors=True)
    workspaces.remove(path, repo.root)
    assert path not in worktree_paths(repo.root)


def test_copy_takes_listed_files_and_ignores_the_rest(repo):
    (repo.root / ".env").write_text("TOKEN=1")
    (repo.root / "config").mkdir()
    (repo.root / "config" / "local.json").write_text("{}")
    made = workspaces.create(NAME, "main", repo.root, cfg(copy=[".env", "config/*.json", "missing.txt"]))
    path = Path(made["path"])
    assert (path / ".env").read_text() == "TOKEN=1"
    assert (path / "config" / "local.json").is_file()
    assert not (path / "missing.txt").exists()


def test_copy_never_follows_a_symlink_out_of_the_repo(repo, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("outside")
    try:
        (repo.root / "link.txt").symlink_to(secret)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available")
    made = workspaces.create(NAME, "main", repo.root, cfg(copy=["link.txt"]))
    assert not (Path(made["path"]) / "link.txt").exists()


def test_a_copied_file_does_not_replace_a_tracked_one(repo):
    made = workspaces.create(NAME, "main", repo.root, cfg())
    path = Path(made["path"])
    (repo.root / "README.md").write_text("changed in main")
    assert workspaces.copy_files(repo.root, path, ["README.md"]) == []
    assert (path / "README.md").read_text() == "# project\n"


def test_config_validates_the_workspace_and_base_keys(tmp_path):
    file = tmp_path / "config.toml"
    for text in ('[workspace]\ncopy = "x"', '[workspace]\ncopy = ["../x"]', '[workspace]\nsetup = ""',
                 '[workspace]\nroot = 3', '[git]\nbase = ""'):
        file.write_text(text)
        with pytest.raises(FactoryError) as exc:
            config.load_config(file)
        assert exc.value.code == "config_invalid"
    file.write_text('[workspace]\ncopy = [".env"]\nsetup = "make"\n[git]\nbase = "develop"')
    loaded = config.load_config(file)
    assert loaded["workspace"]["setup"] == "make" and loaded["git"]["base"] == "develop"


# ---- base branch

def test_the_base_branch_comes_from_the_config_first(repo):
    assert workspaces.base_branch(repo.root, "develop") == "develop"
    assert workspaces.base_branch(repo.root, "origin/develop") == "develop"


@pytest.mark.parametrize(("ref", "branch"), [
    ("release/1.x", "release/1.x"), ("refs/remotes/origin/release/1.x", "release/1.x"),
    ("refs/heads/trunk", "trunk"), ("main", "main")])
def test_configured_base_forms(repo, ref, branch):
    assert workspaces.base_branch(repo.root, ref) == branch


def test_then_from_origin_head(repo):
    git("branch", "trunk", cwd=repo.root)
    git("push", "-q", "origin", "trunk", cwd=repo.root)
    git("remote", "set-head", "origin", "trunk", cwd=repo.root)
    assert workspaces.base_branch(repo.root, None) == "trunk"


def test_then_main_or_master(repo):
    git("remote", "set-head", "origin", "-d", cwd=repo.root)
    assert workspaces.base_branch(repo.root, None) == "main"
    git("branch", "-m", "main", "master", cwd=repo.root)
    git("update-ref", "-d", "refs/remotes/origin/main", cwd=repo.root)
    assert workspaces.base_branch(repo.root, None) == "master"


def test_else_a_clear_error(repo):
    git("remote", "set-head", "origin", "-d", cwd=repo.root)
    git("branch", "-m", "main", "odd", cwd=repo.root)
    git("update-ref", "-d", "refs/remotes/origin/main", cwd=repo.root)
    with pytest.raises(FactoryError) as exc:
        workspaces.base_branch(repo.root, None)
    assert exc.value.code == "base_branch_unknown" and "[git]" in exc.value.next


def test_orcas_base_ref_is_not_read(project, fake_orca, capsys):
    git("remote", "set-head", "origin", "-d", cwd=project.root)
    assert cli(capsys, "task", "list")[0] == 0
    assert not [c for c in fake_orca.calls() if c[:2] == ["repo", "show"]]


# ---- hooks

def test_a_hook_comes_from_the_config_else_from_orca_yaml(repo):
    (repo.root / "orca.yaml").write_text("scripts:\n  setup: make setup\n  archive: make clean\n")
    assert workspaces.hook(repo.root, cfg(), "setup") == "make setup"
    assert workspaces.hook(repo.root, cfg(setup="./mine"), "setup") == "./mine"
    assert workspaces.hook(repo.root, cfg(setup="./mine"), "archive") == "make clean"
    (repo.root / "orca.yaml").unlink()
    assert workspaces.hook(repo.root, cfg(), "setup") is None


def test_a_hook_gets_orcas_environment_and_ours(repo, tmp_path):
    made = workspaces.create(NAME, "main", repo.root, cfg())
    path = Path(made["path"])
    out = tmp_path / "env.json"
    command = script(tmp_path, f"import json,os\njson.dump({{k: v for k, v in os.environ.items() "
                               f"if k.startswith(('ORCA_', 'SWFACTORY_'))}}, open({str(out)!r}, 'w'))\n"
                               "print('cwd', os.getcwd())\n")
    done = workspaces.run_hook(command, path, workspaces.hook_env(repo.root, path, NAME), 60)
    assert done.exit_code == 0 and str(path) in done.output
    env = json.loads(out.read_text())
    assert env["ORCA_ROOT_PATH"] == env["SWFACTORY_ROOT_PATH"] == str(repo.root)
    assert env["ORCA_WORKTREE_PATH"] == env["SWFACTORY_WORKTREE_PATH"] == str(path)
    assert env["SWFACTORY_WORKSPACE_NAME"] == NAME and env["SWFACTORY_BRANCH"] == NAME


def test_a_hook_that_fails_or_runs_too_long_says_so(repo, tmp_path):
    path = Path(workspaces.create(NAME, "main", repo.root, cfg())["path"])
    failed = workspaces.run_hook(script(tmp_path, "import sys\nprint('password=hunter2secret')\nsys.exit(3)\n"),
                                 path, {}, 60)
    assert failed.exit_code == 3 and "hunter2secret" not in failed.output
    slow = workspaces.run_hook(script(tmp_path, "import time\ntime.sleep(60)\n"), path, {}, 1)
    assert slow.exit_code is None


def test_old_records_with_an_orca_id_are_still_read():
    assert workspaces.path_of({"orca_id": "repo-id::/w/CHG-1", "branch": "b"}) == Path("/w/CHG-1")
    assert workspaces.path_of({"path": "/w/new", "orca_id": "x::/w/old"}) == Path("/w/new")
    with pytest.raises(KeyError):
        workspaces.path_of({"orca_id": "no-separator"})


# ---- the setup hook in the task flow

def configure_setup(project, tmp_path, code=0):
    file = tmp_path / "setup.py"
    file.write_text(f"import sys\nprint('installing')\nsys.exit({code})\n")
    command = f'"{sys.executable}" "{file}"'
    config = project.root / ".factory/config.toml"
    before = config.read_text() if config.exists() else ""
    config.write_text(f"{before}\n[workspace]\nsetup = {json.dumps(command)}\n")
    return command


def test_launch_hands_the_setup_hook_to_the_first_run_only(project, store, capsys, tmp_path):
    command = configure_setup(project, tmp_path)
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    assert cli(capsys, "task", "launch", TASK, "--agent", "claude")[0] == 0
    run = runs.read(store.root, store.read_task(TASK)["attempts"][-1]["run"])
    assert run["setup"]["command"] == command and run["setup"]["exit_code"] is None
    assert run["setup"]["env"]["SWFACTORY_WORKTREE_PATH"] == run["cwd"]
    _, shown = cli(capsys, "task", "show", TASK)
    assert shown["data"]["setup"] == "pending"
    runs.update(store.root, run["id"], lambda r: r["setup"].update(exit_code=0))  # its launcher ran it
    _, shown = cli(capsys, "task", "show", TASK)
    assert shown["data"]["setup"] == "done"


def test_task_setup_runs_the_hook_and_records_it(project, store, capsys, tmp_path):
    configure_setup(project, tmp_path)
    cli(capsys, "task", "claim", TASK)
    code, out = cli(capsys, "task", "setup", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["workspace"]["setup"]["exit_code"] == 0
    cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert runs.read(store.root, store.read_task(TASK)["attempts"][-1]["run"])["setup"] is None


def test_a_failing_task_setup_is_an_error_with_the_output(project, store, capsys, tmp_path):
    configure_setup(project, tmp_path, code=5)
    cli(capsys, "task", "claim", TASK)
    code, out = cli(capsys, "task", "setup", TASK)
    assert (code, out["error"]["code"]) == (3, "setup_failed")
    assert "installing" in out["error"]["message"] and "task setup" in out["error"]["next"]
    assert store.read_task(TASK)["workspace"]["setup"]["exit_code"] == 5
    assert cli(capsys, "task", "show", TASK)[1]["data"]["setup"] == "failed"


def test_task_setup_without_a_hook_says_so(project, capsys):
    cli(capsys, "task", "claim", TASK)
    code, out = cli(capsys, "task", "setup", TASK)
    assert (code, out["error"]["code"]) == (3, "no_setup_hook")


@pytest.mark.parametrize("name", ["../x", "a/b", "..", "", "-x", "a\\b", "/abs"])
def test_a_workspace_name_is_one_safe_path_component(repo, name):
    with pytest.raises(FactoryError) as caught:
        workspaces.create(name, "main", repo.root, cfg())
    assert caught.value.code == "workspace_name_invalid"


def test_copy_patterns_never_leave_the_checkout(repo, tmp_path):
    (repo.root.parent / "outside.txt").write_text("secret")
    target = tmp_path / "target"
    target.mkdir()
    assert workspaces.copy_files(repo.root, target, ["../outside.txt", str(repo.root.parent / "outside.txt")]) == []
    assert not any(target.rglob("outside.txt"))


def test_a_failed_copy_removes_the_new_worktree_and_branch(repo, monkeypatch):
    def broken(*args):
        raise RuntimeError("disk full")

    monkeypatch.setattr(workspaces, "copy_files", broken)
    with pytest.raises(RuntimeError):
        workspaces.create(NAME, "main", repo.root, cfg())
    assert not (repo.root.parent / "project-worktrees" / NAME).exists()
    assert git("branch", "--list", NAME, cwd=repo.root) == ""
    assert len(worktree_paths(repo.root)) == 1


def test_claim_works_without_orca_installed_or_running(project, store, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("SWFACTORY_ORCA", json.dumps([str(tmp_path / "no-such-orca")]))
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["state"] == "in_progress" and Path(out["data"]["path"]).is_dir()
    assert out["warnings"] == []  # Orca is optional: nothing to tell


def test_claim_works_with_orca_not_running(project, store, capsys, fake_orca):
    fake_orca.fail("status", code="runtime_unavailable", message="Orca is closed")
    fake_orca.fail("repo show", code="runtime_unavailable", message="Orca is closed")
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["state"] == "in_progress"


def test_task_setup_waits_for_the_workspace_lock(project, store, capsys, tmp_path):
    import threading

    from swfactory.core import system

    configure_setup(project, tmp_path)
    cli(capsys, "task", "claim", TASK)
    path = Path(store.read_task(TASK)["workspace"]["path"])
    done = []
    with system.exclusive_lock(workspaces.setup_lock(path)):
        thread = threading.Thread(target=lambda: done.append(cli(capsys, "task", "setup", TASK)[0]))
        thread.start()
        thread.join(1.5)
        assert thread.is_alive() and not done  # a launcher's setup holds the lock
    thread.join(30)
    assert done == [0]


def test_a_setup_done_in_another_folder_does_not_count(project, store, capsys, tmp_path):
    configure_setup(project, tmp_path)
    cli(capsys, "task", "claim", TASK)
    other = runs.create(store.root, {"kind": "task", "id": TASK}, "lead", "claude", "p", str(tmp_path / "elsewhere"),
                        "t", None, None)
    runs.update(store.root, other["id"], lambda r: r.update(setup={"exit_code": 0}))
    _, shown = cli(capsys, "task", "show", TASK)
    assert shown["data"]["setup"] == "pending"


def test_remove_leaves_worktree_when_cwd_is_inside_it(repo, monkeypatch):
    path = Path(workspaces.create(NAME, "main", repo.root, cfg())["path"])
    sub = path / "nested"
    sub.mkdir()
    monkeypatch.chdir(sub)

    workspaces.remove(path, repo.root)

    assert Path.cwd().resolve() == repo.root.resolve()
    assert not path.exists() and path not in worktree_paths(repo.root)

