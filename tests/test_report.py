"""`swfactory report`: a redacted, read-only block to paste into a bug report."""

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import set_home

from swfactory import report
from swfactory.cli import main

FAKE_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"


def write_tool(folder: Path, name: str, version: str) -> Path:
    """A fake CLI that prints a version (and refuses anything but --version)."""
    script = folder / f"fake_{name}.py"
    script.write_text(
        "import sys\n"
        f"if sys.argv[1:] != ['--version']:\n    sys.exit(9)\n"
        f"print({version!r})\n"
    )
    return script


def use_tool(monkeypatch: pytest.MonkeyPatch, name: str, script: Path | None) -> None:
    variable = f"SWFACTORY_{name.upper()}"
    if script is None:
        monkeypatch.setenv(variable, str(script or f"/nonexistent/{name}"))
    else:
        monkeypatch.setenv(variable, json.dumps([sys.executable, str(script)]))


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """claude, codex and uv present, with fake versions."""
    for name, version in (("claude", "2.0.1 (Claude Code)"), ("codex", "codex-cli 0.9.0"), ("uv", "uv 0.5.1")):
        use_tool(monkeypatch, name, write_tool(tmp_path, name, version))


@pytest.fixture
def project(repo: Any, fake_orca: Any, fake_gh: Any, tools: None, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.chdir(repo.root)
    return repo


def run_report(capsys: pytest.CaptureFixture[str], *flags: str) -> tuple[int, str]:
    code = main(["report", *flags])
    return code, capsys.readouterr().out


def data_of(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    code, out = run_report(capsys, "--json")
    assert code == 0, out
    envelope = json.loads(out)
    assert envelope["ok"] is True
    data: dict[str, Any] = envelope["data"]
    return data


def test_json_shape(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    data = data_of(capsys)
    assert list(data) == ["report_version", "swfactory", "tools", "orca", "agents", "repo", "doctor", "redacted"]
    assert data["report_version"] == 1
    assert set(data["swfactory"]) == {"version", "install", "python", "os"}
    assert set(data["swfactory"]["os"]) == {"system", "release", "machine"}
    assert data["tools"]["git"]
    assert data["tools"]["gh"] == {"version": "2.0.0", "authenticated": True}
    assert data["tools"]["uv"] == "0.5.1"
    assert set(data["orca"]) == {"installed", "version", "min_version", "meets_min", "running", "reachable",
                                 "local", "missing_commands"}
    assert set(data["redacted"]) == {"home_paths", "repo_paths", "secrets"}


def test_orca_present(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    orca = data_of(capsys)["orca"]
    assert orca == {"installed": True, "version": "1.4.229", "min_version": "1.4.229", "meets_min": True,
                    "running": True, "reachable": True, "local": True, "missing_commands": []}


def test_orca_missing_exits_zero(project: Any, monkeypatch: pytest.MonkeyPatch,
                                 capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("SWFACTORY_ORCA", "/nonexistent/orca")
    code, out = run_report(capsys)
    assert code == 0
    assert "installed: no" in out
    data = data_of(capsys)
    assert data["orca"]["installed"] is False
    assert data["orca"]["running"] is None
    assert data["doctor"]["problems_count"] == 1
    assert data["doctor"]["problems"][0].startswith("Orca: ")


def test_orca_not_running(project: Any, fake_orca: Any,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    fake_orca.fail("status", "runtime_unavailable", "no app")
    orca = data_of(capsys)["orca"]
    assert orca["running"] is False and orca["reachable"] is None


def test_orca_remote_is_not_probed(project: Any, monkeypatch: pytest.MonkeyPatch, fake_orca: Any,
                                   capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("ORCA_PAIRING_CODE", "x")
    orca = data_of(capsys)["orca"]
    assert orca["local"] is False and orca["installed"] is None
    assert fake_orca.calls() == []


def test_agents_found(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    agents = data_of(capsys)["agents"]
    assert agents == {"claude": {"found": True, "version": "2.0.1"}, "codex": {"found": True, "version": "0.9.0"}}


def test_agents_missing(project: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    use_tool(monkeypatch, "claude", None)
    use_tool(monkeypatch, "codex", None)
    use_tool(monkeypatch, "uv", None)
    data = data_of(capsys)
    assert data["agents"] == {"claude": {"found": False, "version": None}, "codex": {"found": False, "version": None}}
    assert data["tools"]["uv"] is None


@pytest.mark.skipif(sys.platform == "win32", reason="needs an executable script on PATH")
def test_agent_found_on_path(project: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                             capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("SWFACTORY_CLAUDE")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "claude"
    script.write_text("#!/bin/sh\necho '3.1.4 (Claude Code)'\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert data_of(capsys)["agents"]["claude"] == {"found": True, "version": "3.1.4"}


def test_agent_timeout_is_recorded(project: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                   capsys: pytest.CaptureFixture[str]) -> None:
    slow = tmp_path / "slow.py"
    slow.write_text("import time\ntime.sleep(30)\n")
    use_tool(monkeypatch, "codex", slow)
    monkeypatch.setattr(report, "VERSION_TIMEOUT", 0.5)
    assert data_of(capsys)["agents"]["codex"] == {"found": True, "version": "timeout"}


def test_gh_missing(project: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("SWFACTORY_GH", "/nonexistent/gh")
    assert data_of(capsys)["tools"]["gh"] == {"version": None, "authenticated": None}


def test_gh_not_authenticated(project: Any, fake_gh: Any, capsys: pytest.CaptureFixture[str]) -> None:
    fake_gh.fail()
    assert data_of(capsys)["tools"]["gh"] == {"version": "2.0.0", "authenticated": False}


def test_outside_a_repo(tools: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_orca: Any,
                        fake_gh: Any, capsys: pytest.CaptureFixture[str]) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    code, out = run_report(capsys)
    assert code == 0
    assert "not in a git repository" in out
    data = data_of(capsys)
    assert data["repo"] is None and data["doctor"] is None
    assert data["orca"]["installed"] is True


def test_repo_without_factory(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    repo = data_of(capsys)["repo"]
    assert repo["factory_present"] is False
    assert repo["tasks"] == {} and repo["template_drift"] is None


def test_repo_with_factory(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    factory = project.root / ".factory"
    (factory / "state").mkdir(parents=True)
    (factory / "config.toml").write_text(
        'schema_version = 1\n[board]\nport = 9001\n[review]\nquality = "SECRET-VALUE"\n'
        '[templates]\n".claude/skills/factory-init/SKILL.md" = "sha256:abc"\n')
    for task, state in (("CHG-1.1", "done"), ("CHG-1.2", "done"), ("CHG-1.3", "in_progress")):
        (factory / "state" / f"{task}.json").write_text(json.dumps({"task": task, "state": state, "title": "TOP"}))
    (factory / "state" / "CHG-1.3.events.jsonl").write_text("{}\n")
    out = json.dumps(data_of(capsys))
    repo = json.loads(out)["repo"]
    assert repo["factory_present"] is True and repo["schema_version"] == 1
    assert repo["tasks"] == {"done": 2, "in_progress": 1}
    assert repo["config"]["review"] == ["quality"]
    assert repo["config"]["templates"] == "1 entries"
    assert repo["board_port"] == 9001
    assert "SECRET-VALUE" not in out and "TOP" not in out and "sha256" not in out


def test_default_board_port_is_omitted(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    (project.root / ".factory").mkdir()
    (project.root / ".factory" / "config.toml").write_text("schema_version = 1\n[board]\nport = 8765\n")
    assert data_of(capsys)["repo"]["board_port"] is None


def test_template_drift(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    from swfactory import init

    (project.root / ".factory").mkdir()
    for rel, text in init._skill_files().items():
        mark = init.MARK.search(text)
        if mark:
            file = project.root / ".claude/skills" / rel
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text if rel != "factory-init/SKILL.md" else text.replace(f"@{mark.group(2)} ", "@0 "))
    drift = data_of(capsys)["repo"]["template_drift"]
    assert drift["outdated"] == 1 and drift["current"] > 10
    assert drift["outdated_files"][0].startswith(".claude/skills/factory-init/SKILL.md@0")
    assert drift["missing"] == drift["checked"] - drift["current"] - 1  # the .agents copy is not installed


def test_report_changes_nothing(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    from test_doctor import snapshot

    (project.root / ".factory" / "state").mkdir(parents=True)
    before = snapshot(project.root)
    data_of(capsys)
    assert snapshot(project.root) == before


def test_redaction(project: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_orca: Any,
                   capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home" / "carlota_zz"
    home.mkdir(parents=True)
    set_home(monkeypatch, home)
    monkeypatch.setenv("USER", "carlota_zz")
    monkeypatch.setenv("LOGNAME", "carlota_zz")
    # A problem message and a settings warning that carry the home, repo, user and a token.
    (project.root / ".claude").mkdir()
    (project.root / ".claude" / "settings.json").write_text('{"permissions": {"defaultMode": "bypassPermissions"}}')
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text('{"permissions": {"defaultMode": "bypassPermissions"}}')
    (project.root / "docs").mkdir()
    (project.root / "docs" / "notes.md").write_text("see /factory-implement\n")
    fake_orca.fail("status", "boom", f"cannot reach {home}/orca for carlota_zz with token={FAKE_TOKEN} {FAKE_TOKEN}")

    code, text = run_report(capsys)
    code_json, as_json = run_report(capsys, "--json")
    assert code == code_json == 0
    for out in (text, as_json):
        assert FAKE_TOKEN not in out
        assert str(home) not in out and "carlota_zz" not in out
        assert str(project.root) not in out and str(tmp_path) not in out
        assert "~" in out and "<repo>" in out
    data = json.loads(as_json)["data"]
    assert data["redacted"]["home_paths"] >= 2
    assert data["redacted"]["repo_paths"] >= 1
    assert data["redacted"]["secrets"] >= 2


def test_markdown_shape(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = run_report(capsys)
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == "<details><summary>swfactory report v1</summary>"
    assert lines[2] == "```text"
    assert lines[-3] == "```" and lines[-1] == "</details>"
    assert out.count("```") == 2
    for heading in ("[swfactory]", "[tools]", "[orca]", "[agents]", "[repo]", "[doctor]", "[redacted]"):
        assert heading in lines
    assert "claude.version: 2.0.1" in lines
    assert "gh.authenticated: yes" in lines
    assert "ok" not in lines[0]


def test_usage_error_keeps_its_code(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["report", "--nope"]) == 2


def test_human_never_uses_stderr_for_a_report(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    main(["report"])
    assert capsys.readouterr().err == ""
