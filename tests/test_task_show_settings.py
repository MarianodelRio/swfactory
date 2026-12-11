"""`task show` carries the effective `[docs.adr]` and `[language]` settings the skills follow."""

import json
import re

import pytest
from test_claim_launch import CHANGE, DESIGN, FOLDER, TASK

from swfactory.cli import main
from swfactory.memory import ADR_FILE


@pytest.fixture
def project(repo, fake_orca, monkeypatch, capsys):
    monkeypatch.chdir(repo.root)
    folder = repo.root / FOLDER
    folder.mkdir(parents=True)
    (folder / "design.md").write_text(DESIGN)
    assert main(["design", "approve", CHANGE, "--message", "apruebo CHG-0012"]) == 0
    capsys.readouterr()
    return repo


def shown(project, capsys, config=""):
    (project.root / ".factory/config.toml").write_text(config)
    code = main(["task", "show", TASK, "--json", "--full"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return out["data"]


def test_task_show_adr_defaults_to_docs_decisions(project, capsys):
    adr = shown(project, capsys)["adr"]
    assert adr["dir"] == "docs/decisions"
    assert adr["filename_regex"] == ADR_FILE.pattern
    assert re.compile(adr["superseded_marker"]).search("Status: superseded by 0002")


def test_task_show_adr_gives_the_configured_settings(project, capsys):
    config = ('[docs.adr]\ndir = "docs/arquitectura/adr/"\n'
              "filename_regex = '^ADR-(\\d+).*\\.md$'\nsuperseded_marker = 'sustituido'\n")
    assert shown(project, capsys, config)["adr"] == {
        "dir": "docs/arquitectura/adr", "filename_regex": r"^ADR-(\d+).*\.md$", "superseded_marker": "sustituido"}


@pytest.mark.parametrize("config, language", [("", "en"), ('[language]\nartifacts = "es"\n', "es")])
def test_task_show_language(project, capsys, config, language):
    assert shown(project, capsys, config)["language"] == language


@pytest.mark.parametrize("value", ['""', "3", '"es\\nEnglish"'])
def test_an_invalid_language_is_refused(project, capsys, value):
    (project.root / ".factory/config.toml").write_text(f"[language]\nartifacts = {value}\n")
    code = main(["task", "show", TASK, "--json", "--full"])
    assert (code, json.loads(capsys.readouterr().out)["error"]["code"]) == (3, "config_invalid")
