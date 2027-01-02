"""`/factory-init` and `doctor` without Orca, and the first-time trust step (tmp files only: the conftest points
HOME and CODEX_HOME into the test's folder and no agent is installed unless a test says so)."""

import json
import os
import tomllib
from pathlib import Path

import pytest
from conftest import cli
from test_init import plan

from swfactory.adapters import hosts, orca, workspace_host
from swfactory.adapters.agents import get
from swfactory.app.init import detect as init_detect
from swfactory.app.init import trust


@pytest.fixture
def project(repo, fake_gh, monkeypatch):
    monkeypatch.chdir(repo.root)
    (repo.root / "pyproject.toml").write_text('[project]\nname = "x"\n[tool.pytest.ini_options]\n[tool.ruff]\n')
    return repo


@pytest.fixture
def no_orca(monkeypatch, tmp_path):
    monkeypatch.setenv("SWFACTORY_ORCA", str(tmp_path / "no-orca"))


@pytest.fixture
def agents(monkeypatch):
    monkeypatch.setattr(trust, "which", lambda name: f"/bin/{name}")


def apply(capsys, plan_id, *extra):
    code, out = cli(capsys, "init", "--apply", plan_id, *extra)
    assert code == 0, out
    return out


def doctor(capsys):
    code, out = cli(capsys, "doctor")
    assert code == 0, out
    return out["data"]


def claude_json() -> Path:
    return Path.home() / ".claude.json"


def codex_toml() -> Path:
    return Path(os.environ["CODEX_HOME"]) / "config.toml"


# --- Without Orca ---


def test_plan_and_apply_work_without_orca(project, no_orca, capsys):
    report = doctor(capsys)
    assert report["orca"] == {"ok": False, "installed": False, "problem": "Orca is not installed"}
    assert report["problems"] == []
    assert report["terminal"] == {"setting": "auto", "opener": "manual", "label": "your own terminal"}
    data = plan(capsys)
    assert data["orca"] == []
    assert data["terminal"]["opener"] == "manual"
    assert not any("Orca" in w for w in data["warnings"])
    apply(capsys, data["plan_id"])
    config = tomllib.loads((project.root / ".factory/config.toml").read_text())
    assert config["terminal"] == {"open": "auto"}
    assert config["git"]["base"] == "main"


def test_an_existing_config_gets_the_terminal_key(project, no_orca, capsys):
    apply(capsys, plan(capsys)["plan_id"])
    path = project.root / ".factory/config.toml"
    path.write_text(path.read_text().replace('[terminal]\nopen = "auto"\n', ""))
    data = plan(capsys)
    assert {"key": "terminal.open", "action": "add", "value": "auto"} in data["config"]
    apply(capsys, data["plan_id"])
    assert tomllib.loads(path.read_text())["terminal"] == {"open": "auto"}


def test_without_orca_no_agent_hooks_status_is_asked(project, fake_orca, capsys):
    doctor(capsys)
    assert not any(call[:3] == ["agent", "hooks", "status"] for call in fake_orca.calls())


def test_orca_is_a_problem_only_when_it_is_the_terminal(project, no_orca, capsys):
    (project.root / ".factory").mkdir()
    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[terminal]\nopen = "orca"\n')
    report = doctor(capsys)
    assert any(p.startswith("Orca:") for p in report["problems"])
    assert report["terminal"]["opener"] is None


def test_orca_stopped_is_not_a_problem_with_auto(project, fake_orca, capsys):
    fake_orca.fail("status", code="runtime_unavailable", message="Orca is not running")
    report = doctor(capsys)
    assert report["orca"]["ok"] is False and report["orca"]["installed"] is True
    assert report["problems"] == []
    assert report["terminal"]["opener"] == "manual"
    assert plan(capsys)["orca"] == []


def test_with_orca_the_actions_are_planned_and_the_terminal_is_orca(project, fake_orca, capsys):
    data = plan(capsys)
    assert [a["id"] for a in data["orca"]] == ["show-worktrees", "skills-update"]
    assert data["terminal"] == {"setting": "auto", "opener": "orca", "label": "Orca"}


@pytest.mark.parametrize("setting", ["manual", "gnome-terminal"])
def test_with_another_terminal_there_are_no_orca_actions(project, fake_orca, capsys, setting):
    (project.root / ".factory").mkdir()
    (project.root / ".factory/config.toml").write_text(f'schema_version = 1\n[terminal]\nopen = "{setting}"\n')
    assert plan(capsys)["orca"] == []


# --- Trust ---


def test_no_agent_installed_nothing_to_trust(project, no_orca, monkeypatch, capsys):
    monkeypatch.setattr(trust, "which", lambda name: None)  # not even an `agy` of the machine running the tests
    report = doctor(capsys)
    assert report["trust"] == {}
    assert plan(capsys)["trust"] == []


def test_doctor_reports_trust_per_agent_with_the_fix(project, no_orca, agents, capsys):
    report = doctor(capsys)
    assert report["agents"] == {"claude": True, "codex": True, "antigravity": True, "grok": True}
    assert report["trust"]["claude"]["state"] == "not_trusted"
    assert report["trust"]["claude"]["files"][0]["file"] == str(claude_json())
    assert "antigravity" not in report["trust"]  # its folder trust is given per launch: nothing to check
    assert "/factory-init" in report["trust"]["codex"]["fix"]
    assert str(project.root.as_posix()) in report["trust"]["claude"]["fix"]
    assert any("claude does not trust this repository" in w for w in report["warnings"])
    again = doctor(capsys)
    assert {**again, "machine": None} == {**report, "machine": None}  # it only reads (free memory moves)
    assert not claude_json().exists() and not codex_toml().exists()


def test_the_plan_lists_trust_and_changes_nothing(project, no_orca, agents, capsys):
    claude_json().write_text(json.dumps({"userID": "u"}))
    before = claude_json().read_text()
    data = plan(capsys)
    assert [(t["id"], t["files"]) for t in data["trust"]] == [
        ("trust-claude", [str(claude_json())]), ("trust-codex", [str(codex_toml())]),
        ("trust-grok", [str(Path.home() / ".grok" / "trusted_folders.toml")])]
    assert not any("does not trust" in w for w in data["warnings"])  # the plan item says it
    assert claude_json().read_text() == before and not codex_toml().exists()


def test_apply_trusts_with_a_backup_and_is_idempotent(project, no_orca, agents, capsys):
    claude_json().write_text(json.dumps({"userID": "u", "projects": {"/x": {"a": 1}}}))
    data = plan(capsys)
    out = apply(capsys, data["plan_id"])
    results = out["data"]["trust"]
    assert [(r["id"], r["ok"]) for r in results] == [
        ("trust-claude", True), ("trust-codex", True), ("trust-grok", True)]
    assert results[0]["backup"].startswith(".claude.json.swfactory-bak-")
    saved = json.loads(claude_json().read_text())
    assert saved["projects"][project.root.as_posix()] == {"hasTrustDialogAccepted": True}
    assert saved["userID"] == "u" and saved["projects"]["/x"] == {"a": 1}
    assert tomllib.loads(codex_toml().read_text())["projects"][get("codex").trust_key(project.root)] == {
        "trust_level": "trusted"}
    assert (claude_json().parent / results[0]["backup"]).exists()
    assert not any("does not trust" in w for w in out["warnings"])
    assert doctor(capsys)["trust"]["claude"]["state"] == "trusted"
    again = plan(capsys)
    assert again["trust"] == []


def test_an_excluded_trust_item_is_not_applied(project, no_orca, agents, capsys):
    data = plan(capsys)
    out = apply(capsys, data["plan_id"], "--exclude", "trust-claude")
    assert [r["id"] for r in out["data"]["trust"]] == ["trust-codex", "trust-grok"]
    assert not claude_json().exists()
    assert any("claude does not trust" in w for w in out["warnings"])  # doctor still says so


def test_a_file_that_does_not_parse_is_left_alone_with_a_warning(project, no_orca, agents, capsys):
    claude_json().write_text("{broken")
    data = plan(capsys)
    assert [t["id"] for t in data["trust"]] == ["trust-codex", "trust-grok"]
    assert any("not valid JSON" in w for w in data["warnings"])
    out = apply(capsys, data["plan_id"])
    assert claude_json().read_text() == "{broken"
    assert [r["id"] for r in out["data"]["trust"]] == ["trust-codex", "trust-grok"]


def test_orca_account_homes_are_trusted_too(project, fake_orca, agents, tmp_path, capsys):
    home = tmp_path / "account-home"
    home.mkdir()
    fake_orca.respond("account list", {"ok": True, "result": {
        "claude": {"activeAccountId": "a1", "accounts": [{"id": "a1", "home": str(home)}]},
        "codex": {"accounts": []}}})
    data = plan(capsys)
    claude = next(t for t in data["trust"] if t["id"] == "trust-claude")
    assert claude["files"] == [str(claude_json()), str(home / ".claude.json")]
    apply(capsys, data["plan_id"])
    assert json.loads((home / ".claude.json").read_text())["projects"][project.root.as_posix()] == {
        "hasTrustDialogAccepted": True}


def test_without_orca_accounts_are_not_asked(project, no_orca, agents, capsys):
    data = plan(capsys)
    assert next(t for t in data["trust"] if t["id"] == "trust-claude")["files"] == [str(claude_json())]


def test_trust_facts_uses_host_for_terminal_opener(project, no_orca, agents, monkeypatch, tmp_path):
    account_home = tmp_path / "host-account"
    account_home.mkdir()

    class FakeHost(workspace_host.WorkspaceHost):
        name = "fakehost"

        def accounts(self):
            return {"claude": {"accounts": [{"id": "a1", "home": str(account_home)}]}, "codex": {"accounts": []}}

    monkeypatch.setattr(hosts, "HOSTS", (FakeHost(),))
    monkeypatch.setattr(orca, "accounts", lambda: (_ for _ in ()).throw(AssertionError("direct orca.accounts call")))

    found = init_detect.trust_facts(project.root, {"opener": "fakehost"}, [])
    assert str(account_home / ".claude.json") in [f["file"] for f in found["claude"]["files"]]

    found_manual = init_detect.trust_facts(project.root, {"opener": "manual"}, [])
    assert str(account_home / ".claude.json") not in [f["file"] for f in found_manual["claude"]["files"]]


def test_a_trust_failure_is_a_warning_and_the_rest_goes_on(project, no_orca, agents, monkeypatch, capsys):
    real = trust.apply

    def failing(target, when):
        if target.agent == "claude":
            raise trust.TrustError("it cannot be written")
        return real(target, when)

    monkeypatch.setattr(trust, "apply", failing)
    out = apply(capsys, plan(capsys)["plan_id"])
    assert [(r["id"], r["ok"]) for r in out["data"]["trust"]] == [
        ("trust-claude", False), ("trust-codex", True), ("trust-grok", True)]
    assert any("trust claude failed: it cannot be written" in w for w in out["warnings"])


# --- Allow rules ---


def agy_settings() -> Path:
    path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_doctor_reports_missing_allow_rules(project, no_orca, agents, capsys):
    agy_settings().write_text(json.dumps({"permissions": {"allow": ["command(swfactory)"]}}))
    report = doctor(capsys)
    found = report["permissions"]["antigravity"]
    assert found["state"] == "not_trusted" and found["file"] == str(agy_settings())
    assert found["missing"] == ["command(git add)", "command(git commit)", "command(git switch)"]
    assert any("antigravity has no saved allow rule" in w and "/factory-init" in w for w in report["warnings"])


def test_init_adds_allow_rules_only_on_confirmation_and_with_a_backup(project, no_orca, agents, capsys):
    before = json.dumps({"theme": "dark"})
    agy_settings().write_text(before)
    data = plan(capsys)
    assert [(i["id"], i["file"], len(i["rules"])) for i in data["permissions"]] == [
        ("rules-antigravity", str(agy_settings()), 4)]
    assert agy_settings().read_text() == before
    assert not any("allow rule" in w for w in data["warnings"])  # the plan item says it
    out = apply(capsys, data["plan_id"])
    result = out["data"]["permissions"][0]
    assert result["ok"] and (agy_settings().parent / result["backup"]).read_text() == before
    saved = json.loads(agy_settings().read_text())
    assert saved["theme"] == "dark" and saved["permissions"]["allow"] == data["permissions"][0]["rules"]
    assert plan(capsys)["permissions"] == []


def test_excluded_allow_rules_are_not_saved(project, no_orca, agents, capsys):
    agy_settings()
    data = plan(capsys)
    out = apply(capsys, data["plan_id"], "--exclude", "rules-antigravity")
    assert out["data"]["permissions"] == [] and not agy_settings().exists()
    assert any("antigravity has no saved allow rule" in w for w in out["warnings"])
