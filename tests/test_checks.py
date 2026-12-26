"""`[checks]` without a shell: shell-only commands are refused, and a check can name its `cwd`."""

import json

import pytest
from conftest import TASK, cli
from test_shared_verification import define
from test_verify import claimed, configure, store  # noqa: F401  (fixtures)

from swfactory.core import system
from swfactory.domain import verification
from swfactory.store.config import load_config

MARKER = 'python -c "open(\'ran\', \'w\').close()"'


def write_config(repo, body):
    (repo.root / ".factory").mkdir(exist_ok=True)
    (repo.root / ".factory/config.toml").write_text(f"schema_version = 1\n[checks]\n{body}\n")


@pytest.mark.parametrize(("command", "operator"), [
    ("cd apps/x && ruff check .", "cd"), ("make a && pnpm b", "&&"), ("make a || make b", "||"),
    ("make a ; make b", ";"), ("make a | tee log", "|"), ("make a > log", ">"), ("make a >> log", ">>"),
    ("sort < in", "<"), ("server &", "&"),
])
def test_shell_only_reason_names_the_operator_and_the_fix(command, operator):
    reason = system.shell_only(command)
    assert reason is not None and f"`{operator}`" in reason
    assert "without a shell" in reason and "`cwd`" in reason and "Makefile" in reason


@pytest.mark.parametrize("command", [
    "pytest -k 'a or b'", 'grep "a|b" file', "make test", 'grep "&&" file', "grep ';' file",
    r'find . -name x -exec rm {} \;', 'bash -c "cd x && make"', 'tool --filter="a && b"', "echo 'unclosed",
    "",
])
def test_shell_only_accepts_quoted_and_ordinary_commands(command):
    assert system.shell_only(command) is None


def test_shell_only_on_windows_keeps_backslashes(monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", True)
    assert system.shell_only("dir C:\\tools\\ && echo x") is not None
    assert system.shell_only('findstr "a|b" C:\\x\\file') is None


def test_shell_only_check_is_not_run_by_verify(claimed, store, capsys):  # noqa: F811
    configure(claimed, {"lint": f"{MARKER} && {MARKER}"})
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["checks"]["results"] == {"lint": "not_run"}
    assert record["checks"]["status"] == "not_run"
    evidence = (store.root / record["checks"]["evidence"]["lint"]).read_text()
    assert "uses `&&`" in evidence and "set `cwd`" in evidence
    assert not list(claimed.root.parent.rglob("ran"))  # nothing was executed


def test_shell_only_check_is_not_run_by_check(claimed, capsys):  # noqa: F811
    configure(claimed, {"build": f"cd sub && {MARKER}", "test": 'grep -c "a|b" .factory/config.toml'})
    code, out = cli(capsys, "check")
    assert code == 0, out
    results = out["data"]["checks"]
    assert results["build"]["status"] == "not_run" and "uses `cd`" in results["build"]["output"]
    assert results["test"]["status"] != "not_run"
    assert out["data"]["passed"] is False
    assert not (claimed.root / "ran").exists()


def test_check_cwd_runs_inside_the_folder(claimed, store, capsys):  # noqa: F811
    from swfactory.app.task_context import workspace_path

    write_config(claimed, 'test = { command = "python -c \\"import os; print(os.getcwd())\\"", cwd = "sub" }')
    workspace = workspace_path(store.read_task(TASK))
    (workspace / "sub").mkdir()
    define(claimed, {"AC-01": {"check": "test"}, "AC-02": "manual"})
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["checks"]["results"] == {"test": "passed"}
    assert record["acceptance"]["AC-01"]["status"] == "verified"
    evidence = (store.root / record["checks"]["evidence"]["test"]).read_text()
    assert str(workspace / "sub") in evidence and "cwd: sub" in evidence
    assert record["verification_runs"][0]["cwd"] == "sub"


def test_check_cwd_runs_inside_the_folder_for_swfactory_check(claimed, capsys):  # noqa: F811
    write_config(claimed, 'test = { command = "python -c \\"open(\'here\', \'w\').close()\\"", cwd = "sub" }')
    (claimed.root / "sub").mkdir()
    code, out = cli(capsys, "check")
    assert code == 0 and out["data"]["passed"] is True, out
    assert (claimed.root / "sub" / "here").exists()


def test_check_cwd_missing_folder_is_not_run(claimed, store, capsys):  # noqa: F811
    write_config(claimed, 'test = { command = "python -V", cwd = "nope" }')
    code, out = cli(capsys, "check")
    assert out["data"]["checks"]["test"]["status"] == "not_run"
    assert "`nope`" in out["data"]["checks"]["test"]["output"]
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["checks"]["status"] == "not_run"
    assert "`nope`" in (store.root / record["checks"]["evidence"]["test"]).read_text()


def test_string_checks_keep_their_plan_digest(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('schema_version = 1\n[checks]\ntest = "pytest"\nlint = "ruff check ."\n')
    task = {"acceptance": {"AC-01": {"check": "test"}, "AC-02": "pytest -k x", "AC-03": "manual"}}
    entries = verification.plan(task, load_config(path)["checks"])
    assert all("cwd" not in entry for entry in entries)
    # Computed with the code before the table form existed: recorded digests stay current.
    assert verification.digest(entries) == "sha256:acbbad73a3b33f28273b28e264ac59dcb3dbc775fd25f2226e9118d507ae4163"


def test_the_plan_digest_changes_with_cwd(tmp_path):
    task = {"acceptance": {}}
    plain = verification.plan(task, {"test": {"command": "pytest", "cwd": ""}})
    moved = verification.plan(task, {"test": {"command": "pytest", "cwd": "a"}})
    assert moved[0]["cwd"] == "a"
    assert verification.digest(plain) != verification.digest(moved)


def test_init_keeps_a_team_table_check(repo, fake_orca, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo.root)
    line = 'lint = { command = "ruff check .", cwd = "sub" }'
    write_config(repo, line)
    assert cli(capsys, "doctor")[1]["data"]["checks"]["lint"] == "ruff check ."
    plan = cli(capsys, "init", "--plan")[1]["data"]["plan_id"]
    code, out = cli(capsys, "init", "--apply", plan)
    assert code == 0, json.dumps(out)
    assert line in (repo.root / ".factory/config.toml").read_text()


def test_the_plan_digest_changes_with_slot():
    task = {"acceptance": {}}
    default = verification.plan(task, {"lint": {"command": "ruff", "cwd": ""}})
    light = verification.plan(task, {"lint": {"command": "ruff", "cwd": "", "slot": False}})
    assert "slot" not in default[0]
    assert light[0]["slot"] is False
    assert verification.digest(default) != verification.digest(light)
