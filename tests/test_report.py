"""`swfactory report`: a redacted, read-only block to paste into a bug report."""

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import set_home

from swfactory.adapters.agents import get
from swfactory.app import report
from swfactory.app.init import trust
from swfactory.app.init import warnings as init_warnings
from swfactory.cli.dispatch import main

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
    """claude, codex, antigravity, grok and uv present, with fake versions."""
    for name, version in (("claude", "2.0.1 (Claude Code)"), ("codex", "codex-cli 0.9.0"), ("antigravity", "1.5.32"),
                          ("grok", "grok 1.0.122 (6601fc1d2a9d) [stable]"), ("uv", "uv 0.5.1")):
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
    assert list(data) == ["report_version", "swfactory", "tools", "orca", "terminal", "agents", "repo", "trust",
                          "permissions",
                         "doctor", "redacted"]
    assert data["report_version"] == 1
    assert set(data["swfactory"]) == {"version", "install", "python", "os"}
    assert set(data["swfactory"]["os"]) == {"system", "release", "machine"}
    assert data["tools"]["git"]
    assert data["tools"]["gh"] == {"version": "2.0.0", "authenticated": True}
    assert data["tools"]["uv"] == "0.5.1"
    assert set(data["orca"]) == {"installed", "version", "min_version", "meets_min", "running", "reachable",
                                 "local", "missing_commands"}
    assert set(data["redacted"]) == {"home_paths", "repo_paths", "names", "secrets"}


def test_orca_present(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    orca = data_of(capsys)["orca"]
    assert orca == {"installed": True, "version": "1.4.244", "min_version": "1.4.244", "meets_min": True,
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
    assert data["doctor"]["problems_count"] == 0  # Orca is optional
    assert data["terminal"] == {"setting": "auto", "opener": "manual"}


def use_terminal(project: Any, setting: str) -> None:
    (project.root / ".factory").mkdir(exist_ok=True)
    (project.root / ".factory/config.toml").write_text(f'schema_version = 1\n[terminal]\nopen = "{setting}"\n')


def test_orca_missing_is_a_problem_when_it_is_the_terminal(project: Any, monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("SWFACTORY_ORCA", "/nonexistent/orca")
    use_terminal(project, "orca")
    data = data_of(capsys)
    assert data["doctor"]["problems"] == ["Orca: Orca is not installed"]
    assert data["terminal"] == {"setting": "orca", "opener": None}


def test_the_terminal_is_orca_when_it_runs_and_the_setting_allows_it(project: Any,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    assert data_of(capsys)["terminal"] == {"setting": "auto", "opener": "orca"}
    use_terminal(project, "manual")
    assert data_of(capsys)["terminal"] == {"setting": "manual", "opener": "manual"}
    use_terminal(project, "konsole")  # not here (conftest): doctor says the same
    assert data_of(capsys)["terminal"] == {"setting": "konsole", "opener": None}
    use_terminal(project, "nonsense; rm -rf")
    assert data_of(capsys)["terminal"] == {"setting": "other", "opener": "manual"}


def test_permissions_are_the_missing_rules_and_no_path(project: Any, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    assert data_of(capsys)["permissions"] == {}  # no agent installed (conftest)
    monkeypatch.setattr(trust, "which", lambda name: name)
    (Path.home() / ".gemini/antigravity-cli").mkdir(parents=True)
    assert data_of(capsys)["permissions"]["antigravity"]["state"] == "not_trusted"
    code, text = run_report(capsys)
    assert code == 0 and "command(git commit)" in text and str(Path.home()) not in text


def test_trust_is_a_state_per_installed_agent(project: Any, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    assert data_of(capsys)["trust"] == {}  # no agent installed (conftest)
    monkeypatch.setattr(trust, "which", lambda name: name)
    (Path.home() / ".codex").mkdir()
    (Path.home() / ".codex/config.toml").write_text(
        f'[projects.{json.dumps(get("codex").trust_key(project.root))}]\ntrust_level = "trusted"\n', encoding="utf-8")
    (Path.home() / ".claude.json").write_text("{broken")
    code, text = run_report(capsys)
    assert code == 0 and "[trust]" in text and "claude: unreadable" in text and "codex: trusted" in text
    assert str(Path.home()) not in text and "broken" not in text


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
    assert agents == {"claude": {"found": True, "version": "2.0.1"}, "codex": {"found": True, "version": "0.9.0"},
                      "antigravity": {"found": True, "version": "1.5.32"},
                      "grok": {"found": True, "version": "1.0.122"}}


def test_agents_missing(project: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    use_tool(monkeypatch, "claude", None)
    use_tool(monkeypatch, "codex", None)
    use_tool(monkeypatch, "antigravity", None)
    use_tool(monkeypatch, "grok", None)
    use_tool(monkeypatch, "uv", None)
    data = data_of(capsys)
    none = {"found": False, "version": None}
    assert data["agents"] == {"claude": none, "codex": none, "antigravity": none, "grok": none}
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
    from swfactory.app.init import skills as init_skills

    (project.root / ".factory").mkdir()
    for rel, text in init_skills.skill_files().items():
        mark = init_skills.MARK.search(text)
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


def test_redactor_replaces_paths_names_and_secrets_in_values_only() -> None:
    root = Path("/srv/work/proj_zz")
    redactor = report.Redactor(root, frozenset())
    redactor.names = [re.compile(r"(?<![\w-])carlota_zz(?![\w-])")]
    out = redactor.apply({"carlota_zz": f"{root}/a by carlota_zz token={FAKE_TOKEN}"})
    assert out == {"carlota_zz": "<repo>/a by <user> token=" + report.MASK}
    assert redactor.counts["repo_paths"] == 1 and redactor.counts["names"] == 1 and redactor.counts["secrets"] == 1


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


# --- the report is an allowlist: planted text never comes out ----------------------------------


def leaks(capsys: pytest.CaptureFixture[str], *planted: str) -> dict[str, Any]:
    """Run the report as markdown and as JSON (both exit 0); none of `planted` may be in either."""
    code, text = run_report(capsys)
    code_json, as_json = run_report(capsys, "--json")
    assert code == code_json == 0
    for out in (text, as_json):
        for item in planted:
            assert item not in out, item
    data: dict[str, Any] = json.loads(as_json)["data"]
    return data


def write_state(project: Any, task: str, state: Any) -> None:
    folder = project.root / ".factory" / "state"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{task}.json").write_text(json.dumps({"task": task, "state": state}))


def write_config(project: Any, text: str) -> None:
    (project.root / ".factory").mkdir(exist_ok=True)
    (project.root / ".factory" / "config.toml").write_text("schema_version = 1\n" + text)


def test_unknown_task_states_count_as_other(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    write_state(project, "CHG-1.1", FAKE_TOKEN)
    write_state(project, "CHG-1.2", "/home/planted_user/secret")
    write_state(project, "CHG-1.3", ["planted_list"])
    write_state(project, "CHG-1.4", "to_merge")
    data = leaks(capsys, FAKE_TOKEN, "planted_user", "planted_list")
    assert data["repo"]["tasks"] == {"other": 3, "to_merge": 1}


def test_unknown_config_sections_keys_and_values_are_counted(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(project, """
[planted_section]
planted_key = "planted_value"
[review]
quality = "planted_value"
planted_review_key = 1
[checks]
planted_check = "planted_command"
[[environments]]
name = "planted_env"
[approvals.categories.planted_cat]
paths = ["planted_glob"]
[templates]
"planted/path.md" = "sha256:planted_hash"
[docs.adr]
dir = "planted_dir"
planted_adr_key = 1
""")
    data = leaks(capsys, "planted_section", "planted_key", "planted_value", "planted_review_key", "planted_check",
                 "planted_command", "planted_env", "planted_cat", "planted_glob", "planted/path", "planted_hash",
                 "planted_dir", "planted_adr_key")
    assert data["repo"]["config"] == {"approvals": "1 entries", "checks": "1 entries", "docs": ["adr"],
                                      "environments": "1 entries", "review": ["quality"], "templates": "1 entries",
                                      "custom_keys": 2}


def test_a_config_key_that_looks_like_a_token_is_not_listed(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(project, f'{FAKE_TOKEN} = 1\n[review]\n{FAKE_TOKEN} = "x"\n[{FAKE_TOKEN}_s]\nk = 1\n')
    data = leaks(capsys, FAKE_TOKEN, FAKE_TOKEN[:8])
    assert data["repo"]["config"]["custom_keys"] == 3


def test_known_config_keys_are_not_counted_as_custom(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(project, """
[git]
base = "main"
code_scanning = "warn"
[agents]
mcp = "all"
[verify]
exclusive = false
max_parallel = 2
timeout_minutes = 30
ci_checks = "defer"
after_update = "local"
[workspace]
root = "../wt"
copy = []
setup = "uv sync"
archive = "echo bye"
[init]
swfactory_version = "0.1.0"
agent_settings = "applied"
""")
    data = leaks(capsys)
    assert data["repo"]["config"]["custom_keys"] == 0


@pytest.mark.parametrize("weird", [f"1.2 {FAKE_TOKEN}", "/home/planted_user/orca", "v1.2.3", "1.2.3\n", ""])
def test_a_weird_min_version_is_invalid(project: Any, capsys: pytest.CaptureFixture[str], weird: str) -> None:
    write_config(project, f"[orca]\nmin_version = {json.dumps(weird)}\n")
    data = leaks(capsys, FAKE_TOKEN, "planted_user")
    assert data["orca"]["min_version"] == "invalid"


def test_a_good_min_version_is_shown(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(project, '[orca]\nmin_version = "1.4.100"\n')
    assert leaks(capsys)["orca"]["min_version"] == "1.4.100"


def test_a_version_that_prints_a_path_is_unknown(project: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 capsys: pytest.CaptureFixture[str]) -> None:
    use_tool(monkeypatch, "uv", write_tool(tmp_path, "uv2", "/home/planted_user/bin/uv"))
    use_tool(monkeypatch, "claude", write_tool(tmp_path, "claude2", f"tool {FAKE_TOKEN}"))
    use_tool(monkeypatch, "codex", write_tool(tmp_path, "codex2", f"1.2.3+{FAKE_TOKEN}"))
    data = leaks(capsys, "planted_user", FAKE_TOKEN)
    assert data["tools"]["uv"] == "unknown"
    assert data["agents"]["claude"] == {"found": True, "version": "unknown"}
    assert data["agents"]["codex"]["version"] == "1.2.3"


def test_orca_stderr_and_exceptions_never_reach_the_report(project: Any, tmp_path: Path, fake_orca: Any,
                                                           monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home" / "planted_user"
    home.mkdir(parents=True)
    set_home(monkeypatch, home)
    (project.root / ".factory").mkdir(exist_ok=True)
    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[terminal]\nopen = "orca"\n')
    fake_orca.fail("status", "boom", f"cannot reach {home}/orca token={FAKE_TOKEN}")
    data = leaks(capsys, str(home), "planted_user", FAKE_TOKEN, "cannot reach")
    assert data["orca"]["running"] is False
    assert data["doctor"]["problems"] == ["Orca: Orca is installed but not running"]
    monkeypatch.setenv("SWFACTORY_ORCA", str(tmp_path / "missing" / "planted_user"))
    data = leaks(capsys, "planted_user")
    assert data["doctor"]["problems"] == ["Orca: Orca is not installed"]


def test_orca_version_goes_through_the_parser(project: Any, fake_orca: Any, tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    script = write_tool(tmp_path, "orca2", f"/home/planted_user/orca {FAKE_TOKEN}")
    use_tool(monkeypatch, "orca", script)
    data = leaks(capsys, "planted_user", FAKE_TOKEN)
    assert data["orca"]["version"] == "unknown"


@pytest.mark.parametrize("name", ["git", "claude", "codex", "orca", "root", "admin", "test"])
def test_a_user_named_like_a_label_does_not_corrupt_labels(project: Any, monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str], name: str) -> None:
    monkeypatch.setenv("USER", name)
    monkeypatch.setenv("USERNAME", name)
    monkeypatch.setattr(report.platform, "node", lambda: name)
    code, out = run_report(capsys)
    assert code == 0 and "<user>" not in out
    assert "claude.version: 2.0.1" in out and "git: " in out and "[orca]" in out
    data = data_of(capsys)
    assert "claude" in data["agents"] and "git" in data["tools"]
    assert data["redacted"]["names"] == 0


def test_only_real_names_are_searched_for() -> None:
    labels = frozenset({"orca", "claude"})
    assert report.usable_names({"abc", "carlota_zz", "Orca", "claude", ""}, labels) == {"carlota_zz"}


def test_a_name_is_counted_when_replaced() -> None:
    redactor = report.Redactor(None, frozenset())
    redactor.names = [re.compile(r"(?<![\w-])carlota_zz(?![\w-])")]
    assert redactor.text("carlota_zz and carlota_zz") == "<user> and <user>"
    assert redactor.counts["names"] == 2


def test_home_as_a_prefix_of_the_repo_path(project: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    set_home(monkeypatch, tmp_path)  # the repository is inside the home folder
    assert str(project.root).startswith(str(tmp_path))
    redactor = report.Redactor(project.root, frozenset())
    assert redactor.text(f"{project.root}/src and {tmp_path}/other") == "<repo>/src and ~/other"
    assert redactor.counts["repo_paths"] == 1 and redactor.counts["home_paths"] == 1
    leaks(capsys, str(project.root), str(tmp_path))


def test_windows_paths_match_in_any_case_and_slash() -> None:
    pattern = report.path_pattern("C:\\Users\\Ana", windows=True)
    for spelling in ("C:\\Users\\Ana\\repo", "c:/users/ana/repo", "C:/Users\\ANA", "C:\\USERS/ana"):
        assert pattern.sub("~", spelling).startswith("~"), spelling
    assert pattern.sub("~", "C:\\Users\\Anabel") == "~bel"
    assert pattern.sub("~", "D:\\Users\\Ana") == "D:\\Users\\Ana"
    posix = report.path_pattern("/home/ana", windows=False)
    assert posix.sub("~", "/HOME/ana") == "/HOME/ana" and posix.sub("~", "/home/ana/x") == "~/x"


@pytest.mark.skipif(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs permissions that are enforced")
def test_an_unreadable_template_file_still_exits_zero(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    from swfactory.app.init import skills as init_skills

    (project.root / ".factory").mkdir()
    rel = next(rel for rel, text in init_skills.skill_files().items() if init_skills.MARK.search(text))
    file = project.root / ".claude/skills" / rel
    file.parent.mkdir(parents=True)
    file.write_text("x")
    file.chmod(0)
    try:
        data = leaks(capsys, str(project.root))
    finally:
        file.chmod(0o644)
    assert data["repo"]["template_drift"]["unreadable"] == 1


def test_a_section_that_fails_is_unavailable(project: Any, monkeypatch: pytest.MonkeyPatch,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("planted_failure /home/planted_user")

    monkeypatch.setattr(report, "_swfactory", boom)
    monkeypatch.setattr(report, "_repo", boom)
    monkeypatch.setattr(report.orca, "snapshot", boom)
    data = leaks(capsys, "planted_failure", "planted_user")
    assert data["swfactory"] == data["repo"] == data["orca"] == "unavailable"


def test_doctor_warnings_are_counted_per_category(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    (project.root / "docs").mkdir()
    (project.root / "docs" / "planted_note.md").write_text("see /factory-implement\n")
    data = leaks(capsys, "planted_note", "factory-implement")
    assert data["doctor"]["warnings_count"] == 1
    assert data["doctor"]["warnings"]["stale_reference"] == 1


def test_outdated_skills_are_counted_by_doctor(project: Any, capsys: pytest.CaptureFixture[str]) -> None:
    file = project.root / ".claude/skills/factory-build/SKILL.md"
    file.parent.mkdir(parents=True)
    file.write_text("<!-- factory-template: skills/factory-build@0 -->\n")
    data = data_of(capsys)
    # one warning for the customized file (no recorded hash) and one for the missing ones
    assert data["doctor"]["warnings"]["skills_outdated"] == 2


def test_a_failing_doctor_check_is_unavailable(project: Any, monkeypatch: pytest.MonkeyPatch,
                                               capsys: pytest.CaptureFixture[str]) -> None:
    def boom(_root: Path) -> list[str]:
        raise OSError("planted_failure")

    monkeypatch.setitem(init_warnings.DOCTOR_FILE_CHECKS, "stale_reference", boom)
    data = leaks(capsys, "planted_failure")
    assert data["doctor"]["warnings"]["stale_reference"] == "unavailable"


def test_shell_only_checks_are_counted_under_check_commands(project: Any,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    write_config(project, '[checks]\nbuild = "make a && pnpm b"\ntest = "make test"\n')
    data = data_of(capsys)
    assert data["doctor"]["warnings"]["check_commands"] == 1


def test_the_checkout_root_is_found_from_the_package_wherever_report_lives():
    root = Path(__file__).resolve().parent.parent
    assert report.checkout_root() == root
    assert (root / "pyproject.toml").is_file()


def test_task_counts_read_the_root_they_are_given(project: Any, tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    (project.root / ".factory" / "state").mkdir(parents=True)
    (project.root / ".factory" / "state" / "CHG-1.1.json").write_text(json.dumps({"state": "done"}))
    monkeypatch.chdir(tmp_path)  # elsewhere: the process folder is not the repository
    assert report._task_counts(project.root) == {"done": 1}


def test_report_build_parses_config_once(project: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    write_config(project, '[checks]\ntest = "pytest"\n')
    calls = 0
    real_raw = report._raw_config

    def counted(path: Path) -> dict[str, Any] | None:
        nonlocal calls
        calls += 1
        return real_raw(path)

    monkeypatch.setattr(report, "_raw_config", counted)
    report.build(project.root)
    assert calls == 1
