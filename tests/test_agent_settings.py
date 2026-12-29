"""`/factory-init`'s cheap agent settings and quiet check commands."""

import json
import tomllib

import pytest
from conftest import cli
from test_init import apply, plan, project  # noqa: F401

from swfactory.adapters import agents as agent_providers
from swfactory.app.init.detect import quiet_command

CLAUDE = agent_providers.get("claude").repo_settings_file
CLAUDE_ENV = agent_providers.get("claude").repo_settings_defaults
CODEX = agent_providers.get("codex").repo_settings_file
CODEX_KEYS = agent_providers.get("codex").repo_settings_defaults


def put(root, path, text):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text)


def record(root):
    return tomllib.loads((root / ".factory/config.toml").read_text())["init"].get("agent_settings")


def env(root):
    return json.loads((root / CLAUDE).read_text()).get("env", {})


def both(repo):
    put(repo.root, ".factory/config.toml",
        'schema_version = 1\n[agents]\nlead = "claude"\nreviewer = "codex"\n')


def test_settings_are_merged_with_a_diff_and_backed_up(project, capsys):  # noqa: F811
    both(project)
    put(project.root, CLAUDE, json.dumps({"model": "x", "env": {"MINE": "1"}}))
    put(project.root, CODEX, '# mine\napproval_policy = "never"\n\n[mcp_servers.a]\ncommand = "a"\n')
    data = plan(capsys)
    assert data["agent_settings"] == [{"id": "agent-settings", "files": [CLAUDE, CODEX]}]
    modified = {item["path"]: item for item in data["modify"]}
    assert "+model_verbosity" in modified[CODEX]["diff"]
    assert f"{CODEX} loads only if this project is trusted in Codex" in data["warnings"]
    assert "BASH_MAX_OUTPUT_LENGTH" in modified[CLAUDE]["diff"]
    result = apply(capsys, data["plan_id"])
    settings = json.loads((project.root / CLAUDE).read_text())
    assert settings["model"] == "x" and settings["env"] == {"MINE": "1", **CLAUDE_ENV}
    codex = tomllib.loads((project.root / CODEX).read_text())
    assert codex == {**CODEX_KEYS, "approval_policy": "never", "mcp_servers": {"a": {"command": "a"}}}
    backup = project.root / ".factory/state/backups" / result["backup"] / "files"
    assert json.loads((backup / CLAUDE).read_text())["env"] == {"MINE": "1"}
    assert (backup / CODEX).read_text().startswith("# mine")
    assert record(project.root) == "applied"
    assert plan(capsys)["agent_settings"] == []


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_only_the_configured_providers_are_proposed(project, capsys, agent):  # noqa: F811
    put(project.root, ".factory/config.toml", f'schema_version = 1\n[agents]\nlead = "{agent}"\n')
    assert plan(capsys)["agent_settings"][0]["files"] == [agent_providers.get(agent).repo_settings_file]


def test_a_declined_proposal_is_not_asked_again(project, capsys):  # noqa: F811
    both(project)
    apply(capsys, plan(capsys)["plan_id"], "--exclude", "agent-settings")
    assert env(project.root) == {} and not (project.root / CODEX).exists()
    assert json.loads((project.root / CLAUDE).read_text())["permissions"]["ask"]  # the ask rules still go in
    assert record(project.root) == "declined"
    again = plan(capsys)
    assert again["agent_settings"] == [] and CODEX not in {i["path"] for i in again["create"]}
    apply(capsys, again["plan_id"])
    assert env(project.root) == {} and record(project.root) == "declined"


def test_a_different_value_is_kept_and_reported(project, capsys):  # noqa: F811
    both(project)
    put(project.root, CLAUDE, json.dumps({"env": {"BASH_MAX_OUTPUT_LENGTH": "50000"}}))
    put(project.root, CODEX, 'model_verbosity = "high"\n')
    data = plan(capsys)
    assert any('keeps BASH_MAX_OUTPUT_LENGTH = "50000"' in w for w in data["warnings"])
    assert any('keeps model_verbosity = "high"' in w for w in data["warnings"])
    apply(capsys, data["plan_id"])
    assert env(project.root)["BASH_MAX_OUTPUT_LENGTH"] == "50000"
    assert tomllib.loads((project.root / CODEX).read_text())["model_verbosity"] == "high"


def test_an_unreadable_settings_file_is_left_alone(project, capsys):  # noqa: F811
    both(project)
    put(project.root, CODEX, "not = = toml\n")
    data = plan(capsys)
    assert data["agent_settings"][0]["files"] == [CLAUDE]
    assert any(f"{CODEX} could not be merged" in w for w in data["warnings"])


def test_doctor_reports_present_and_missing_settings(project, capsys):  # noqa: F811
    both(project)
    put(project.root, CLAUDE, json.dumps({"env": {"BASH_MAX_OUTPUT_LENGTH": "12000"}}))
    code, out = cli(capsys, "doctor")
    assert code == 0, out
    found = out["data"]["agent_settings"]
    assert found["record"] == "propose"
    assert found["providers"]["claude"]["present"] == ["BASH_MAX_OUTPUT_LENGTH"]
    assert "CLAUDE_CODE_GOAL_CHECKIN_MINUTES" in found["providers"]["claude"]["missing"]
    assert found["providers"]["codex"]["missing"] == list(CODEX_KEYS)


@pytest.mark.parametrize("command, quiet", [
    ("pytest", "pytest -q --no-header -rN --tb=short"),
    ("uv run pytest -q --tb=long", "uv run pytest -q --tb=long --no-header -rN"),
    ("ruff check .", "ruff check . --output-format=concise"),
    ("uv run mypy src", "uv run mypy src --no-pretty --hide-error-context"),
    ("npm test", "npm test -- --silent"),
    ("npm run test", "npm run test -- --silent"),
    ("eslint src", "eslint src --format=unix"),
    ("eslint --format json src", None),
    ("make test", None),
    ("ruff format --check", None),
    ("pytest -q --no-header -rN --tb=short", None),
    ("npm test -- --silent", None),
    ("pytest 'unclosed", None),
])
def test_quiet_command(command, quiet):
    assert quiet_command(command) == quiet


def test_quiet_variants_are_suggested_never_written(project, capsys):  # noqa: F811
    code, out = cli(capsys, "doctor")
    assert code == 0, out
    assert out["data"]["quiet_checks"]["test"] == {"command": "pytest", "quiet": quiet_command("pytest")}
    apply(capsys, plan(capsys)["plan_id"])
    checks = tomllib.loads((project.root / ".factory/config.toml").read_text())["checks"]
    assert checks == {"test": "pytest", "lint": "ruff check ."}


def test_antigravity_has_no_settings_file_and_nothing_crashes(project, capsys, monkeypatch):  # noqa: F811
    from swfactory.app.init import trust
    monkeypatch.setattr(trust, "which", lambda name: name if name == "agy" else None)  # only agy is installed
    data = plan(capsys)
    assert data["agent_settings"] == [] and data["trust"] == []
    code, out = cli(capsys, "doctor")
    assert code == 0, out
    assert out["data"]["agent_settings"]["providers"] == {} and out["data"]["trust"] == {}
    put(project.root, ".factory/config.toml", 'schema_version = 1\n[agents]\nlead = "antigravity"\n')
    monkeypatch.setattr(trust, "which", lambda name: name)
    data = plan(capsys)
    assert data["agent_settings"] == []  # nothing proposed for it, and none for providers it does not use
    assert not any("antigravity" in item["id"] for item in data["trust"])
    apply(capsys, data["plan_id"])
