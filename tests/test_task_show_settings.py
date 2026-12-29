"""`task show` carries the effective `[docs.adr]` and `[language]` settings the skills follow."""

import json
import re

import pytest
from conftest import TASK

from swfactory.app.memory import ADR_FILE, adr_settings
from swfactory.app.task_context import Context, task_config
from swfactory.cli.dispatch import main
from swfactory.core.output import FactoryError
from swfactory.store.state import TaskStore


def _ctx(tmp_path, config=""):
    factory_dir = tmp_path / ".factory"
    factory_dir.mkdir(parents=True, exist_ok=True)
    (factory_dir / "config.toml").write_text(config, encoding="utf-8")
    return Context(tmp_path, TaskStore(factory_dir / "state"))


def shown(project, capsys, config=""):
    (project.root / ".factory/config.toml").write_text(config)
    code = main(["task", "show", TASK, "--json", "--full"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return out["data"]


def test_task_show_adr_defaults_to_docs_decisions(tmp_path):
    adr = adr_settings(task_config(_ctx(tmp_path))["docs"]["adr"])
    assert adr["dir"] == "docs/decisions"
    assert adr["filename_regex"] == ADR_FILE.pattern
    assert re.compile(adr["superseded_marker"]).search("Status: superseded by 0002")


def test_task_show_adr_gives_the_configured_settings(tmp_path):
    config = ('[docs.adr]\ndir = "docs/arquitectura/adr/"\n'
              "filename_regex = '^ADR-(\\d+).*\\.md$'\nsuperseded_marker = 'sustituido'\n")
    adr = adr_settings(task_config(_ctx(tmp_path, config))["docs"]["adr"])
    assert adr == {
        "dir": "docs/arquitectura/adr", "filename_regex": r"^ADR-(\d+).*\.md$", "superseded_marker": "sustituido"}


@pytest.mark.parametrize("config, language", [("", "en"), ('[language]\nartifacts = "es"\n', "es")])
def test_task_show_language(tmp_path, config, language):
    assert task_config(_ctx(tmp_path, config))["language"]["artifacts"] == language


@pytest.mark.parametrize("value", ['""', "3", '"es\\nEnglish"'])
def test_an_invalid_language_is_refused(tmp_path, value):
    with pytest.raises(FactoryError) as exc_info:
        task_config(_ctx(tmp_path, f"[language]\nartifacts = {value}\n"))
    assert (exc_info.value.exit_code, exc_info.value.code) == (3, "config_invalid")


def test_task_show_carries_settings_end_to_end(project, capsys):
    config = '[docs.adr]\ndir = "docs/adr"\n[language]\nartifacts = "es"\n'
    data = shown(project, capsys, config)
    assert data["adr"]["dir"] == "docs/adr"
    assert data["language"] == "es"


def test_task_show_reports_review_agent_and_why(project, store, fake_orca, capsys):
    from conftest import cli
    cfg = '[agents]\nreviewer = "antigravity"\n'
    (project.root / ".factory/config.toml").write_text(cfg)
    cli(capsys, "task", "claim", TASK)
    cli(capsys, "task", "launch", TASK, "--agent", "antigravity", "--reviewer", "claude")
    data = shown(project, capsys, cfg)
    assert data["review_agent"] == {
        "agent": "claude", "source": "chosen", "config": "antigravity",
        "why": "chosen at launch; config says Antigravity",
    }

    # Recover without launch: new attempt has no reviewer and falls back to config.
    cli(capsys, "task", "recover", TASK, "--confirm", "--replace")
    data = shown(project, capsys, cfg)
    assert data["review_agent"]["agent"] == "antigravity"
    assert data["review_agent"]["source"] == "config"
    assert data["review_agent"]["config"] == "antigravity"
    assert "recover" in data["review_agent"]["why"] and "[agents] reviewer" in data["review_agent"]["why"]

    # Old record without reviewer_source shows no reason.
    store.update_task(TASK, lambda s: {
        **s, "attempts": [{**s["attempts"][-1], "reviewer": "claude", "reviewer_source": None}]}, "test")
    data = shown(project, capsys, cfg)
    assert data["review_agent"] == {"agent": "claude", "source": None, "config": "antigravity", "why": None}

