import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import CHANGE, DESIGN, FOLDER, cli

from swfactory.app import design
from swfactory.domain import design_model
from swfactory.store import critiques


@pytest.fixture
def project(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    folder = repo.root / FOLDER
    folder.mkdir(parents=True)
    (folder / "design.md").write_text(DESIGN)
    return repo


def record_path(project):
    return project.root / ".factory/state/critiques" / f"{CHANGE}.json"


def shown(capsys):
    return cli(capsys, "design", "show", CHANGE)[1]["data"]["critique"]


def test_a_design_without_a_record_has_no_critique(project, capsys):
    critique = shown(capsys)
    assert critique["status"] == "none" and critique["blockers"] == []
    assert critique["current_digest"].startswith("sha256:")


def test_start_records_the_exact_version_and_show_says_running(project, capsys):
    code, out = cli(capsys, "design", "critique", "start", CHANGE, "--agent", "claude")
    assert code == 0, out
    digest = design_model.digest(DESIGN)
    assert out["data"] == {"change": CHANGE, "round": "C1", "design_digest": digest}
    stored = json.loads(record_path(project).read_text())
    assert stored["rounds"][0]["design_digest"] == digest and stored["rounds"][0]["result"] is None
    critique = shown(capsys)
    assert (critique["status"], critique["round"], critique["reviewed_digest"]) == ("running", "C1", digest)
    assert not (project.root / FOLDER / "critique.json").exists()  # the design folder stays clean


def test_start_needs_a_design(project, capsys):
    (project.root / FOLDER / "design.md").unlink()
    code, out = cli(capsys, "design", "critique", "start", CHANGE)
    assert code == 3 and out["error"]["code"] == "design_invalid"


def test_result_with_blockers_then_a_pass_for_the_same_version(project, capsys):
    cli(capsys, "design", "critique", "start", CHANGE)
    code, out = cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "blockers",
                    "--blocker", "no rollback", "--blocker", "AC-02 is not a command")
    assert code == 0, out
    assert out["data"]["critique"]["status"] == "reviewed"
    assert shown(capsys)["blockers"] == ["no rollback", "AC-02 is not a command"]
    cli(capsys, "design", "critique", "start", CHANGE)  # the second round supersedes the first
    code, out = cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "pass", "--notes", "fixed")
    assert code == 0 and out["data"]["round"] == "C2"
    critique = shown(capsys)
    assert (critique["status"], critique["blockers"], critique["round"]) == ("reviewed", [], "C2")


def test_editing_the_design_after_the_review_is_another_version(project, capsys):
    cli(capsys, "design", "critique", "start", CHANGE)
    cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "blockers", "--blocker", "x")
    (project.root / FOLDER / "design.md").write_text(DESIGN + "\nOne more line.\n")
    critique = shown(capsys)
    assert (critique["status"], critique["blockers"]) == ("other_version", ["x"])
    assert critique["reviewed_digest"] != critique["current_digest"]
    text = (project.root / FOLDER / "design.md").read_text()
    warnings = design.critique_warnings(CHANGE, critique)
    assert "reviewed version was another" in warnings[0] and "1 blocker" in warnings[0], text[:0]


def test_result_is_checked(project, capsys):
    code, out = cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "pass")
    assert (code, out["error"]["code"]) == (3, "critique_not_started")
    cli(capsys, "design", "critique", "start", CHANGE)
    assert cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "blockers")[1]["error"]["code"] \
        == "usage_error"
    assert cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "pass", "--blocker", "x")[0] == 2
    code, out = cli(capsys, "design", "critique", "result", CHANGE, "--round", "C9", "--verdict", "pass")
    assert (code, out["error"]["code"]) == (3, "critique_not_started")


def test_an_unanswered_critique_is_abandoned_after_a_while(project, capsys):
    cli(capsys, "design", "critique", "start", CHANGE)
    stored = json.loads(record_path(project).read_text())
    old = datetime.now(UTC) - timedelta(minutes=design.CRITIQUE_STALE_MINUTES + 1)
    stored["rounds"][0]["started_at"] = old.strftime("%Y-%m-%dT%H:%M:%SZ")
    record_path(project).write_text(json.dumps(stored))
    critique = shown(capsys)
    assert critique["status"] == "abandoned"
    assert design.critique_warnings(CHANGE, critique) == []


def test_the_record_is_masked(project, capsys):
    secret = "sk-ant-api03-" + "a1B2c3D4e5F6g7H8i9J0" * 2
    cli(capsys, "design", "critique", "start", CHANGE)
    cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "blockers", "--blocker", f"leaks {secret}",
        "--notes", f"key {secret}")
    assert secret not in record_path(project).read_text()


def test_the_module_writes_atomically_per_change(tmp_path):
    critiques.start(tmp_path, "CHG-1", "sha256:a")
    critiques.start(tmp_path, "CHG-1", "sha256:b")
    assert [r["id"] for r in critiques.read(tmp_path, "CHG-1")["rounds"]] == ["C1", "C2"]
    assert critiques.read(tmp_path, "CHG-2") is None


def test_result_refuses_a_round_that_already_has_a_result(project, capsys):
    cli(capsys, "design", "critique", "start", CHANGE)
    assert cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "pass")[0] == 0
    for extra in ([], ["--round", "C1"]):
        code, out = cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "blockers",
                        "--blocker", "late", *extra)
        assert (code, out["error"]["code"]) == (3, "critique_already_recorded")
        assert f"design critique start {CHANGE}" in out["error"]["next"]


def test_too_fast_critique_adds_flag_and_warning(project, capsys):
    cli(capsys, "design", "critique", "start", CHANGE)
    cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "pass")
    critique = shown(capsys)
    assert critique.get("too_fast") is True
    warnings = design.critique_warnings(CHANGE, critique)
    assert len(warnings) == 1
    assert f"the critique of {CHANGE} was recorded " in warnings[0]
    assert "s after it started: no critic could have read the design in that time" in warnings[0]

    stored = json.loads(record_path(project).read_text())
    recorded = datetime.strptime(stored["rounds"][0]["result"]["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    stored["rounds"][0]["started_at"] = (recorded - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    record_path(project).write_text(json.dumps(stored))
    critique = shown(capsys)
    assert not critique.get("too_fast")
    assert design.critique_warnings(CHANGE, critique) == []
