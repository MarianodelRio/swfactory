import json
from pathlib import Path

import pytest
import yaml
from conftest import CHANGE, FOLDER, TASK, cli, git
from test_design_parse import VALID

from swfactory.cli.dispatch import main
from swfactory.store.state import TaskStore

# CHG-0012-01 has AC-01 (a command) and AC-02 (manual).
DESIGN = VALID.replace("depends_on: [CHG-0012-01, CHG-0007-03]", "depends_on: [CHG-0012-01]").replace(
    '"pytest tests/bookings/test_recurrence.py::test_weekly"', '\'python -c "import sys; sys.exit(0)"\'')


@pytest.fixture
def claimed(repo, fake_orca, monkeypatch, capsys):
    monkeypatch.chdir(repo.root)
    folder = repo.root / FOLDER
    folder.mkdir(parents=True)
    (folder / "design.md").write_text(DESIGN)
    assert main(["design", "approve", CHANGE, "--message", "apruebo CHG-0012"]) == 0
    assert main(["task", "claim", TASK]) == 0
    capsys.readouterr()
    return repo


@pytest.fixture
def store(claimed):
    return TaskStore(claimed.root / ".factory" / "state")


def configure(repo, checks):
    lines = ["schema_version = 1", "[checks]"] + [f"{k} = {json.dumps(v)}" for k, v in checks.items()]
    (repo.root / ".factory").mkdir(exist_ok=True)
    (repo.root / ".factory/config.toml").write_text("\n".join(lines) + "\n")


def set_ac_command(store, claimed, command):
    path = claimed.root / FOLDER / "tasks.yaml"
    data = yaml.safe_load(path.read_text())
    data["tasks"][0]["acceptance"]["AC-01"] = command
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def test_verify_passes(claimed, store, capsys):
    configure(claimed, {"test": 'python -c "print(42)"'})
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["checks"]["status"] == "passed"
    assert record["checks"]["results"] == {"test": "passed"}
    assert record["acceptance"]["AC-01"]["status"] == "verified"
    assert record["acceptance"]["AC-02"]["status"] == "pending"  # manual, untouched
    evidence = claimed.root / ".factory/state" / record["acceptance"]["AC-01"]["evidence"]
    assert "exit code: 0" in evidence.read_text()
    check_evidence = (claimed.root / ".factory/state" / record["checks"]["evidence"]["test"]).read_text()
    assert "42" in check_evidence


def test_commands_run_in_the_task_workspace(claimed, store, capsys):
    configure(claimed, {"where": 'python -c "import os; print(os.getcwd())"'})
    cli(capsys, "task", "verify", TASK)
    record = store.read_task(TASK)
    workspace = record["workspace"]["path"]
    text = (claimed.root / ".factory/state" / record["checks"]["evidence"]["where"]).read_text()
    assert workspace in text


def test_verify_fails(claimed, store, capsys):
    configure(claimed, {"lint": 'python -c "import sys; sys.exit(3)"'})
    set_ac_command(store, claimed, 'python -c "import sys; sys.exit(1)"')
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0
    record = store.read_task(TASK)
    assert record["checks"]["status"] == "failed"
    assert record["acceptance"]["AC-01"]["status"] == "failed"
    assert "exit code: 3" in (claimed.root / ".factory/state" / record["checks"]["evidence"]["lint"]).read_text()


def test_command_that_cannot_run_is_not_run(claimed, store, capsys):
    configure(claimed, {"typecheck": "no-such-tool-xyz src"})
    set_ac_command(store, claimed, "'unterminated")
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["checks"]["status"] == "not_run"
    assert record["checks"]["results"]["typecheck"] == "not_run"
    assert record["acceptance"]["AC-01"]["status"] == "not_run"


def test_no_checks_configured(claimed, store, capsys):
    cli(capsys, "task", "verify", TASK)
    assert store.read_task(TASK)["checks"]["status"] == "not_run"


def test_manual_evidence(claimed, store, capsys, tmp_path):
    shot = tmp_path / "calendar.png"
    shot.write_bytes(b"\x89PNG fake")
    code, out = cli(capsys, "task", "verify", TASK, "--manual", "AC-02", "--evidence", str(shot))
    assert code == 0, out
    ac = store.read_task(TASK)["acceptance"]["AC-02"]
    assert ac["status"] == "verified"
    assert ac["evidence"].endswith(".png")
    assert (claimed.root / ".factory/state" / ac["evidence"]).read_bytes() == b"\x89PNG fake"


def test_manual_evidence_errors(claimed, capsys, tmp_path):
    code, out = cli(capsys, "task", "verify", TASK, "--manual", "AC-02", "--evidence", str(tmp_path / "x"))
    assert (code, out["error"]["code"]) == (3, "evidence_not_found")
    (tmp_path / "note.txt").write_text("ok")
    code, out = cli(capsys, "task", "verify", TASK, "--manual", "AC-01", "--evidence", str(tmp_path / "note.txt"))
    assert (code, out["error"]["code"]) == (3, "ac_not_manual")
    code, out = cli(capsys, "task", "verify", TASK, "--manual", "AC-09", "--evidence", str(tmp_path / "note.txt"))
    assert (code, out["error"]["code"]) == (3, "ac_not_in_task")


def manual(capsys, *extra):
    return cli(capsys, "task", "verify", TASK, "--manual", "AC-02", *extra)


@pytest.mark.parametrize(("flags", "expected"), [([], "agent"), (["--by", "person"], "person"),
                                                  (["--by", "agent"], "agent")])
def test_manual_by_is_stored(claimed, store, capsys, tmp_path, flags, expected):
    (tmp_path / "note.txt").write_text("looks right")
    code, out = manual(capsys, "--evidence", str(tmp_path / "note.txt"), *flags)
    assert code == 0, out
    assert store.read_task(TASK)["acceptance"]["AC-02"]["by"] == expected


def test_manual_by_only_goes_with_new_evidence(claimed, capsys, tmp_path):
    (tmp_path / "note.txt").write_text("ok")
    for argv in (["--by", "person"], ["--manual", "AC-02", "--refresh", "--reason", "x", "--by", "person"],
                 ["--manual", "AC-02", "--evidence", str(tmp_path / "note.txt"), "--by", "robot"]):
        code, _ = cli(capsys, "task", "verify", TASK, *argv)
        assert code == 2, argv


def test_manual_refresh_rebinds_the_existing_evidence(claimed, store, capsys, tmp_path):
    (tmp_path / "note.txt").write_text("looks right")
    assert manual(capsys, "--evidence", str(tmp_path / "note.txt"), "--by", "person")[0] == 0
    before = store.read_task(TASK)["acceptance"]["AC-02"]
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    head = claimed.commit("tests/test_x.py", "x = 1\n", "only tests", cwd=workspace)
    code, out = manual(capsys, "--refresh", "--reason", "only tests changed")
    assert code == 0, out
    after = store.read_task(TASK)["acceptance"]["AC-02"]
    assert after["commit"] == git("rev-parse", "HEAD", cwd=workspace) != before["commit"], head
    assert after["previous_commit"] == before["commit"]
    assert after["reason"] == "only tests changed" and after["refreshed_at"]
    assert (after["evidence"], after["by"], after["status"]) == (before["evidence"], "person", "verified")


def test_manual_refresh_masks_the_reason(claimed, store, capsys, tmp_path):
    (tmp_path / "note.txt").write_text("ok")
    assert manual(capsys, "--evidence", str(tmp_path / "note.txt"))[0] == 0
    secret = "ghp_" + "a1B2" * 9
    code, out = manual(capsys, "--refresh", "--reason", f"token {secret}")
    assert code == 0, out
    assert secret not in json.dumps(store.read_task(TASK)) + json.dumps(out)


def test_manual_refresh_needs_earlier_evidence(claimed, store, capsys, tmp_path):
    code, out = manual(capsys, "--refresh", "--reason", "still holds")
    assert (code, out["error"]["code"]) == (3, "evidence_not_found")
    (tmp_path / "note.txt").write_text("ok")
    assert manual(capsys, "--evidence", str(tmp_path / "note.txt"))[0] == 0
    (claimed.root / ".factory/state" / store.read_task(TASK)["acceptance"]["AC-02"]["evidence"]).unlink()
    code, out = manual(capsys, "--refresh", "--reason", "still holds")
    assert (code, out["error"]["code"]) == (3, "evidence_not_found")


@pytest.mark.parametrize("argv", [
    ["--manual", "AC-02", "--refresh"],
    ["--manual", "AC-02", "--refresh", "--reason", "  "],
    ["--manual", "AC-02", "--refresh", "--reason", "x", "--evidence", "note.txt"],
    ["--manual", "AC-02", "--reason", "x", "--evidence", "note.txt"],
    ["--manual", "AC-02"],
    ["--refresh", "--reason", "x"],
])
def test_manual_refresh_flags_are_refused(claimed, store, capsys, argv):
    code, _ = cli(capsys, "task", "verify", TASK, *argv)
    assert code == 2
    assert store.read_task(TASK)["acceptance"].get("AC-02", {}).get("status") != "verified"


def test_verify_needs_a_started_task(claimed, capsys):
    code, out = cli(capsys, "task", "verify", "CHG-0012-02")
    assert (code, out["error"]["code"]) == (3, "task_not_started")


def test_evidence_lives_in_the_main_checkout(claimed, store, capsys, monkeypatch):
    configure(claimed, {"test": 'python -c "print(1)"'})
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    monkeypatch.chdir(workspace)
    cli(capsys, "task", "verify", TASK)
    assert (claimed.root / ".factory/state/evidence" / TASK).is_dir()
    assert not (workspace / ".factory/state").exists()


def test_each_run_keeps_its_own_evidence(claimed, store, capsys):
    configure(claimed, {"test": 'python -c "print(1)"'})
    cli(capsys, "task", "verify", TASK)
    first = store.read_task(TASK)["checks"]["evidence"]["test"]
    configure(claimed, {"test": 'python -c "import sys; sys.exit(3)"'})
    cli(capsys, "task", "verify", TASK)
    second = store.read_task(TASK)["checks"]["evidence"]["test"]
    assert first != second
    assert "exit code: 0" in (claimed.root / ".factory/state" / first).read_text()
    assert "exit code: 3" in (claimed.root / ".factory/state" / second).read_text()


def test_verify_records_uncommitted_files(claimed, store, capsys):
    configure(claimed, {"test": 'python -c "print(1)"'})
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    code, out = cli(capsys, "task", "verify", TASK)
    assert store.read_task(TASK)["checks"]["dirty"] is False
    assert out["warnings"] == []
    (workspace / "draft.py").write_text("x = 1\n")
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["checks"]["dirty"] is False  # untracked: not part of the branch, a warning
    assert any(w.startswith("untracked files") and "draft.py" in w for w in out["warnings"])
    (workspace / "README.md").write_text("changed\n")
    code, out = cli(capsys, "task", "verify", TASK, "--dirty")
    assert store.read_task(TASK)["checks"]["dirty"] is True
    assert any("uncommitted changes" in w for w in out["warnings"])


def test_check_runs_the_project_checks_here(repo, fake_orca, monkeypatch, capsys):
    monkeypatch.chdir(repo.root)
    configure(repo, {"test": 'python -c "print(1)"', "lint": 'python -c "import sys; sys.exit(\'bad style\')"'})
    assert main(["check", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["passed"] is False
    assert (data["checks"]["test"]["status"], data["checks"]["lint"]["status"]) == ("passed", "failed")
    assert "bad style" in data["checks"]["lint"]["output"]
    assert not (repo.root / ".factory/state").exists()  # nothing recorded


def test_check_without_checks(repo, fake_orca, monkeypatch, capsys):
    monkeypatch.chdir(repo.root)
    assert main(["check", "--json"]) == 3
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "checks_missing"


def test_verify_refuses_uncommitted_code_before_running_or_queueing(claimed, store, capsys, tmp_path):
    marker = tmp_path / "ran"
    (claimed.root / ".factory").mkdir(exist_ok=True)
    (claimed.root / ".factory/config.toml").write_text(
        f'schema_version = 1\n[checks]\ntest = "python -c \\"open(r\'{marker.as_posix()}\', \'w\').close()\\""\n'
        "[verify]\nexclusive = true\n",
        encoding="utf-8",
    )
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    claimed.commit("src/a.py", "A = 1\n", "Add a", cwd=workspace)
    (workspace / "src/a.py").write_text("A = 2\n")
    before = store.read_task(TASK)

    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 3, out
    assert out["error"]["code"] == "workspace_not_clean"
    assert "commit first" in out["error"]["next"]
    assert not marker.exists()
    assert store.read_task(TASK) == before
    assert not (store.root / "locks" / "verify-queue").exists()


def test_verify_allows_uncommitted_docs_only_edits(claimed, store, capsys):
    configure(claimed, {"test": 'python -c "print(1)"'})
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    claimed.commit("docs/guide.md", "# Guide\n", "Add guide", cwd=workspace)
    (workspace / "docs/guide.md").write_text("# Guide\nupdated\n")

    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["checks"]["status"] == "passed"


def test_verify_dirty_and_only_still_run_with_uncommitted_code(claimed, store, capsys):
    configure(claimed, {"test": 'python -c "print(1)"'})
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    claimed.commit("src/a.py", "A = 1\n", "Add a", cwd=workspace)
    (workspace / "src/a.py").write_text("A = 2\n")

    code, out = cli(capsys, "task", "verify", TASK, "--only", "test")
    assert code == 0, out
    assert store.read_task(TASK)["checks"]["dirty"] is True

    code, out = cli(capsys, "task", "verify", TASK, "--dirty")
    assert code == 0, out
    assert store.read_task(TASK)["checks"]["dirty"] is True


def test_verify_fails_on_invalid_workspace_config(claimed, store, capsys):
    configure(claimed, {"test": 'python -c "print(1)"'})
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    bad_config = (
        'schema_version = 1\n[checks]\ntest = "python -c \\"print(1)\\""\n'
        '[[environments]]\nname = "prod"\ndeploy_command = "deploy {unknown}"\n'
    )
    claimed.commit(".factory/config.toml", bad_config, "Add invalid deploy placeholder", cwd=workspace)

    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 3, out
    assert out["error"]["code"] == "config_invalid"
    assert ".factory/config.toml" in out["error"]["message"]
    assert "{unknown}" in out["error"]["message"]

    finish_code, finish_out = cli(capsys, "task", "finish", TASK, "--memory", "none")
    assert finish_code == 3, finish_out
    assert finish_out["error"]["code"] == "gates_not_met"


def test_verify_passes_on_valid_changed_workspace_config(claimed, store, capsys):
    configure(claimed, {"test": 'python -c "print(1)"'})
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    good_config = (
        'schema_version = 1\n[checks]\ntest = "python -c \\"print(1)\\""\n'
        '[[environments]]\nname = "prod"\ndeploy_command = "deploy {sha}"\n'
    )
    claimed.commit(".factory/config.toml", good_config, "Add valid deploy command", cwd=workspace)

    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["checks"]["status"] == "passed"


def test_verify_passes_on_unchanged_workspace_config(claimed, store, capsys):
    configure(claimed, {"test": 'python -c "print(1)"'})
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    same = (claimed.root / ".factory/config.toml").read_text(encoding="utf-8")
    claimed.commit(".factory/config.toml", same, "Match main config", cwd=workspace)

    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["checks"]["status"] == "passed"


def test_verify_workspace_config_missing_in_one_side(claimed, store, capsys):
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    assert not (claimed.root / ".factory/config.toml").exists()
    bad_config = (
        'schema_version = 1\n'
        '[[environments]]\nname = "prod"\ndeploy_command = "deploy {unknown}"\n'
    )
    claimed.commit(".factory/config.toml", bad_config, "Add invalid config when main has none", cwd=workspace)

    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 3, out
    assert out["error"]["code"] == "config_invalid"
    assert ".factory/config.toml" in out["error"]["message"]
