"""Golden tests pinning today's provider behaviour (claude, codex, antigravity) before AgentProvider refactor."""

from __future__ import annotations

import json
import ntpath
import tomllib
from pathlib import Path

import pytest
from conftest import cli, set_home

from swfactory.adapters.agents import commands as agents
from swfactory.app.init import trust
from swfactory.core import system
from swfactory.core.output import FactoryError
from swfactory.supervisor import launcher

POSIX_PROGRAM = ["/opt/my tools/python3", "-m", "swfactory"]
WINDOWS_PROGRAM = ["C:\\Program Files\\Python\\python.exe", "-m", "swfactory"]


@pytest.fixture(autouse=True)
def isolated_provider_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(system, "WINDOWS", False)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    set_home(monkeypatch, home)
    for var in ("SWFACTORY_CLAUDE", "SWFACTORY_CODEX", "SWFACTORY_ANTIGRAVITY", "SWFACTORY_GROK"):
        monkeypatch.delenv(var, raising=False)


# --- 1. launch_argv and resume_argv -------------------------------------------------------------


def test_launch_argv_golden_all_providers(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").write_text(json.dumps({
        "mcpServers": {
            "context7": {"command": "npx", "args": ["-y", "@upstash/context7-mcp"]},
            "other": {"command": "echo"},
        },
    }), encoding="utf-8")

    # Claude: without model/effort/settings/mcp, then with all of them
    assert agents.launch_argv("claude", "go", None, None, "sid-1") == [
        "claude", "--session-id", "sid-1", "--", "go",
    ]
    assert agents.launch_argv("claude", "go", "opus", "high", "sid-1", '{"hooks":{}}', mcp="none") == [
        "claude", "--session-id", "sid-1", "--model", "opus", "--effort", "high",
        "--settings", '{"hooks":{}}', "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--", "go",
    ]
    assert agents.launch_argv("claude", "go", None, None, "sid-1", mcp=["context7", "missing"], cwd=tmp_path) == [
        "claude", "--session-id", "sid-1", "--strict-mcp-config",
        "--mcp-config", '{"mcpServers":{"context7":{"command":"npx","args":["-y","@upstash/context7-mcp"]}}}',
        "--", "go",
    ]

    # Codex: ignores session_id and mcp; model + effort + list settings
    assert agents.launch_argv("codex", "go", None, None, "ignored", mcp="none") == ["codex", "go"]
    assert agents.launch_argv("codex", "go", "gpt-5", "high", "ignored", ["-c", "hooks.x=1"], mcp=["context7"],
                              cwd=tmp_path) == [
        "codex", "-m", "gpt-5", "-c", 'model_reasoning_effort="high"', "-c", "hooks.x=1", "go",
    ]

    # Antigravity: ignores session_id, effort, and mcp; --model + list settings + --prompt-interactive
    assert agents.launch_argv("antigravity", "go", None, None, "ignored", mcp="none") == [
        "agy", "--prompt-interactive", "go",
    ]
    assert agents.launch_argv("antigravity", "go", "gemini-4-neon", "medium", "ignored",
                              ["--add-dir", "/tmp/hooks"], mcp=["context7"], cwd=tmp_path) == [
        "agy", "--model", "gemini-4-neon", "--effort", "medium", "--add-dir", "/tmp/hooks",
        "--prompt-interactive", "go",
    ]

    # Grok: interactive, session id chosen here; never -p/--single
    assert agents.launch_argv("grok", "go", None, None, "sid-1") == ["grok", "-s", "sid-1", "--", "go"]
    assert agents.launch_argv("grok", "go", "grok-4.7", "high", "sid-1", cwd=tmp_path) == [
        "grok", "-s", "sid-1", "--model", "grok-4.7", "--reasoning-effort", "high",
        "--cwd", str(tmp_path), "--trust", "--", "go",
    ]
    assert "-p" not in agents.launch_argv("grok", "go", None, None, "sid-1")
    assert "--single" not in agents.launch_argv("grok", "go", None, None, "sid-1")


def test_resume_argv_golden_all_providers(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").write_text(json.dumps({
        "mcpServers": {"context7": {"command": "npx"}},
    }), encoding="utf-8")

    # Claude
    assert agents.resume_argv("claude", "sid-1", "continue", None, None, str(tmp_path)) == [
        "claude", "--resume", "sid-1", "--", "continue",
    ]
    assert agents.resume_argv("claude", "sid-1", "continue", "opus", "high", str(tmp_path),
                              "{}", mcp=["context7"]) == [
        "claude", "--resume", "sid-1", "--model", "opus", "--effort", "high",
        "--settings", "{}", "--strict-mcp-config",
        "--mcp-config", '{"mcpServers":{"context7":{"command":"npx"}}}', "--", "continue",
    ]

    # Codex
    assert agents.resume_argv("codex", "sid-9", "continue", None, None, "/w", mcp="none") == [
        "codex", "resume", "sid-9", "-C", "/w", "continue",
    ]
    assert agents.resume_argv("codex", "sid-9", "continue", "gpt-5", "low", "/w", ["-c", "hooks.x=1"]) == [
        "codex", "resume", "sid-9", "-C", "/w", "-m", "gpt-5",
        "-c", 'model_reasoning_effort="low"', "-c", "hooks.x=1", "continue",
    ]

    # Antigravity
    assert agents.resume_argv("antigravity", "conv-9", "continue", None, None, "/w", mcp="none") == [
        "agy", "--conversation", "conv-9", "--prompt-interactive", "continue",
    ]
    assert agents.resume_argv("antigravity", "conv-9", "continue", "gemini-4-neon", "high", "/w",
                              ["--add-dir", "/tmp/hooks"]) == [
        "agy", "--conversation", "conv-9", "--model", "gemini-4-neon", "--effort", "high",
        "--add-dir", "/tmp/hooks", "--prompt-interactive", "continue",
    ]

    # Grok
    assert agents.resume_argv("grok", "sid-1", "continue", None, None, str(tmp_path)) == [
        "grok", "--resume", "sid-1", "--cwd", str(tmp_path), "--trust", "--", "continue",
    ]
    assert agents.resume_argv("grok", "sid-1", "continue", "grok-4.7", "low", str(tmp_path)) == [
        "grok", "--resume", "sid-1", "--model", "grok-4.7", "--reasoning-effort", "low",
        "--cwd", str(tmp_path), "--trust", "--", "continue",
    ]


@pytest.mark.parametrize("provider", ["claude", "codex", "antigravity", "grok"])
def test_resume_without_session_id_raises_session_unknown(provider: str) -> None:
    with pytest.raises(FactoryError) as exc:
        agents.resume_argv(provider, None, "continue", None, None, "/w")
    assert exc.value.code == "session_unknown"


# --- 2. hook_settings (POSIX & Windows) and launcher pre-launch Antigravity hooks --------------


def test_hook_settings_claude_posix_and_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(system, "WINDOWS", False)
    posix_raw = agents.hook_settings("claude", POSIX_PROGRAM)
    assert isinstance(posix_raw, str)
    posix_hooks = json.loads(posix_raw)["hooks"]
    assert tuple(posix_hooks) == agents.CLAUDE_EVENTS
    assert posix_hooks["Stop"] == [{
        "hooks": [{
            "type": "command",
            "command": "'/opt/my tools/python3' -m swfactory agent-event Stop",
            "timeout": 10,
        }],
    }]

    monkeypatch.setattr(system, "WINDOWS", True)
    win_raw = agents.hook_settings("claude", WINDOWS_PROGRAM)
    assert isinstance(win_raw, str)
    win_hooks = json.loads(win_raw)["hooks"]
    assert tuple(win_hooks) == agents.CLAUDE_EVENTS
    assert win_hooks["Stop"] == [{
        "hooks": [{
            "type": "command",
            "command": "& 'C:\\Program Files\\Python\\python.exe' '-m' 'swfactory' 'agent-event' 'Stop'",
            "timeout": 10,
            "shell": "powershell",
        }],
    }]


def test_hook_settings_codex_posix_and_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(system, "WINDOWS", False)
    posix_args = agents.hook_settings("codex", POSIX_PROGRAM)
    assert isinstance(posix_args, list)
    assert posix_args[0] == "--dangerously-bypass-hook-trust"
    assert posix_args[1::2] == ["-c"] * len(agents.CODEX_EVENTS)
    posix_parsed = {
        k: tomllib.loads(pair)["hooks"][k][0]["hooks"][0]
        for k, pair in ((p.split("=", 1)[0].removeprefix("hooks."), p) for p in posix_args[2::2])
    }
    assert tuple(posix_parsed) == agents.CODEX_EVENTS
    assert posix_parsed["Stop"] == {
        "type": "command",
        "command": "'/opt/my tools/python3' -m swfactory agent-event Stop",
        "timeout": 10,
    }

    monkeypatch.setattr(system, "WINDOWS", True)
    win_args = agents.hook_settings("codex", WINDOWS_PROGRAM)
    assert isinstance(win_args, list)
    assert win_args[0] == "--dangerously-bypass-hook-trust"
    win_parsed = {
        k: tomllib.loads(pair)["hooks"][k][0]["hooks"][0]
        for k, pair in ((p.split("=", 1)[0].removeprefix("hooks."), p) for p in win_args[2::2])
    }
    assert win_parsed["Stop"] == {
        "type": "command",
        "command": "'C:\\Program Files\\Python\\python.exe' -m swfactory agent-event Stop",
        "timeout": 10,
        "commandWindows": '"C:\\Program Files\\Python\\python.exe" -m swfactory agent-event Stop',
    }


def test_hook_settings_antigravity_posix_and_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state = tmp_path / "state"
    home = tmp_path / "home"
    cwd = "/work/repo"

    monkeypatch.setattr(system, "WINDOWS", False)
    posix_args = agents.hook_settings("antigravity", POSIX_PROGRAM, state=state, cwd=cwd, home=home)
    assert isinstance(posix_args, list)
    assert posix_args[:3] == ["--add-dir", str(state / "antigravity"), "--settings"]
    assert json.loads(posix_args[3]) == {
        "trustedWorkspaces": [cwd, str(state / "antigravity")],
        "title": {
            "type": "command",
            "command": "'/opt/my tools/python3' -m swfactory agent-event antigravity.Title",
        },
    }

    # With existing user title.command: POSIX wraps both, Windows defers (omits title)
    user_settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    user_settings.parent.mkdir(parents=True)
    user_settings.write_text(json.dumps({"title": {"type": "command", "command": "my-title"}}), encoding="utf-8")

    posix_merged = agents.hook_settings("antigravity", POSIX_PROGRAM, state=state, cwd=cwd, home=home)
    assert isinstance(posix_merged, list)
    assert json.loads(posix_merged[3])["title"]["command"] == (
        'payload=$(cat); printf %s "$payload" | \'/opt/my tools/python3\' -m swfactory agent-event '
        'antigravity.Title; printf %s "$payload" | { my-title\n}'
    )

    monkeypatch.setattr(system, "WINDOWS", True)
    win_merged = agents.hook_settings("antigravity", WINDOWS_PROGRAM, state=state, cwd=cwd, home=home)
    assert isinstance(win_merged, list)
    assert json.loads(win_merged[3]) == {
        "trustedWorkspaces": [cwd, str(state / "antigravity")],
    }


def test_launcher_writes_antigravity_hooks_file_before_launch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state = tmp_path / "state"
    hooks_path = state / "antigravity" / ".agents" / "hooks.json"

    monkeypatch.setattr(system, "WINDOWS", False)
    monkeypatch.setattr(agents, "swfactory_program", lambda: POSIX_PROGRAM)
    args = launcher._hook_settings("antigravity", state, "/work/repo")
    assert isinstance(args, list) and args[:2] == ["--add-dir", str(state / "antigravity")]
    assert json.loads(hooks_path.read_text(encoding="utf-8")) == {
        "swfactory": {
            "SessionStart": [{
                "type": "command",
                "command": "'/opt/my tools/python3' -m swfactory agent-event antigravity.SessionStart",
                "timeout": 10,
            }],
            "PreInvocation": [{
                "type": "command",
                "command": "'/opt/my tools/python3' -m swfactory agent-event antigravity.PreInvocation",
                "timeout": 10,
            }],
            "PreToolUse": [{
                "matcher": "ask_question|run_command",
                "hooks": [{
                    "type": "command",
                    "command": "'/opt/my tools/python3' -m swfactory agent-event antigravity.PreToolUse",
                    "timeout": 10,
                }],
            }],
            "PostToolUse": [{
                "matcher": "ask_question",
                "hooks": [{
                    "type": "command",
                    "command": "'/opt/my tools/python3' -m swfactory agent-event antigravity.PostToolUse",
                    "timeout": 10,
                }],
            }],
            "Stop": [{
                "type": "command",
                "command": "'/opt/my tools/python3' -m swfactory agent-event antigravity.Stop",
                "timeout": 10,
            }],
        },
    }

    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setattr(agents, "swfactory_program", lambda: WINDOWS_PROGRAM)
    launcher._hook_settings("antigravity", state, "/work/repo")
    assert json.loads(hooks_path.read_text(encoding="utf-8"))["swfactory"]["Stop"][0]["command"] == (
        '"C:\\Program Files\\Python\\python.exe" -m swfactory agent-event antigravity.Stop'
    )


# --- 3. init --plan --json provider-specific items ----------------------------------------------


def test_init_plan_provider_items_fresh_and_merge(repo, fake_orca, fake_gh, monkeypatch, capsys) -> None:
    monkeypatch.chdir(repo.root)
    monkeypatch.setattr(trust, "which", lambda name: name)

    code, out = cli(capsys, "init", "--plan")
    assert code == 0, out
    data = out["data"]

    created = {item["path"] for item in data["create"]}
    for provider_file in (
        ".claude/settings.json",
        ".codex/config.toml",
        ".codex/rules/factory.rules",
        ".agents/hooks.json",
    ):
        assert provider_file in created

    claude_skills = {p.removeprefix(".claude/skills/") for p in created if p.startswith(".claude/skills/")}
    agent_skills = {p.removeprefix(".agents/skills/") for p in created if p.startswith(".agents/skills/")}
    assert claude_skills and claude_skills == agent_skills
    assert "factory-init/SKILL.md" in claude_skills

    assert data["agent_settings"] == [{
        "id": "agent-settings",
        "files": [".claude/settings.json", ".codex/config.toml"],
    }]
    assert [item["id"] for item in data["trust"]] == ["trust-claude", "trust-codex", "trust-grok"]

    # Existing .agents/hooks.json and .claude/settings.json are merged rather than replaced
    (repo.root / ".agents").mkdir(exist_ok=True)
    (repo.root / ".agents" / "hooks.json").write_text(json.dumps({"team-hook": {"Stop": []}}), encoding="utf-8")
    (repo.root / ".claude").mkdir(exist_ok=True)
    (repo.root / ".claude" / "settings.json").write_text(
        json.dumps({"permissions": {"ask": ["Bash(echo:*)"]}}), encoding="utf-8",
    )

    code, merged_out = cli(capsys, "init", "--plan")
    assert code == 0, merged_out
    merged = merged_out["data"]
    modified = {item["path"]: item for item in merged["modify"]}
    assert ".agents/hooks.json" in modified
    assert "swfactory-approvals" in modified[".agents/hooks.json"]["diff"]
    assert "antigravity.PreToolUse" in modified[".agents/hooks.json"]["diff"]
    assert "-  \"team-hook\"" not in modified[".agents/hooks.json"]["diff"]

    assert ".claude/settings.json" in modified
    assert "Bash(swfactory design approve:*)" in modified[".claude/settings.json"]["diff"]
    assert "Bash(swfactory design reject:*)" in modified[".claude/settings.json"]["diff"]
    assert "-      \"Bash(echo:*)\"" not in modified[".claude/settings.json"]["diff"]


# --- 4. trust.py exact edits on sample JSON / TOML ----------------------------------------------


def test_trust_claude_exact_json_edits() -> None:
    file = Path(".claude.json")

    # Empty / missing file
    assert trust.set_claude_trust(None, "/work/repo", file) == (
        '{\n'
        '  "projects": {\n'
        '    "/work/repo": {\n'
        '      "hasTrustDialogAccepted": true\n'
        '    }\n'
        '  }\n'
        '}'
    )

    # Existing file with another project and trailing newline
    before = (
        '{\n'
        '  "userID": "abc",\n'
        '  "projects": {\n'
        '    "/other": {\n'
        '      "hasTrustDialogAccepted": true\n'
        '    }\n'
        '  }\n'
        '}\n'
    )
    assert trust.set_claude_trust(before, "/work/repo", file) == (
        '{\n'
        '  "userID": "abc",\n'
        '  "projects": {\n'
        '    "/other": {\n'
        '      "hasTrustDialogAccepted": true\n'
        '    },\n'
        '    "/work/repo": {\n'
        '      "hasTrustDialogAccepted": true\n'
        '    }\n'
        '  }\n'
        '}\n'
    )

    # Existing untrusted entry keeps sibling keys
    untrusted = (
        '{\n  "projects": {\n    "/work/repo": {\n'
        '      "hasTrustDialogAccepted": false,\n      "n": 1\n    }\n  }\n}\n'
    )
    assert trust.set_claude_trust(untrusted, "/work/repo", file) == (
        '{\n'
        '  "projects": {\n'
        '    "/work/repo": {\n'
        '      "hasTrustDialogAccepted": true,\n'
        '      "n": 1\n'
        '    }\n'
        '  }\n'
        '}\n'
    )

    # Already trusted -> None
    assert trust.set_claude_trust('{"projects": {"/work/repo": {"hasTrustDialogAccepted": true}}}',
                                  "/work/repo", file) is None


def test_trust_codex_exact_toml_edits(monkeypatch: pytest.MonkeyPatch) -> None:
    file = Path("config.toml")

    # Empty / missing file
    assert trust.set_codex_trust(None, "/work/repo", file) == (
        '[projects."/work/repo"]\n'
        'trust_level = "trusted"\n'
    )

    # Existing file with comment and top-level setting keeps existing bytes untouched
    before = '# user config\nmodel = "gpt-5"\n'
    assert trust.set_codex_trust(before, "/work/repo", file) == (
        '# user config\n'
        'model = "gpt-5"\n'
        '\n'
        '[projects."/work/repo"]\n'
        'trust_level = "trusted"\n'
    )

    # Existing project table with trust_level = "untrusted"
    untrusted = (
        '[projects."/work/repo"]\n'
        'trust_level = "untrusted"\n'
        'sandbox_mode = "read-only"\n'
    )
    assert trust.set_codex_trust(untrusted, "/work/repo", file) == (
        '[projects."/work/repo"]\n'
        'trust_level = "trusted"\n'
        'sandbox_mode = "read-only"\n'
    )

    # Existing project table without trust_level
    no_level = '[projects."/work/repo"]\nsandbox_mode = "read-only"\n'
    assert trust.set_codex_trust(no_level, "/work/repo", file) == (
        '[projects."/work/repo"]\n'
        'trust_level = "trusted"\n'
        'sandbox_mode = "read-only"\n'
    )

    # Already trusted -> None
    assert trust.set_codex_trust('[projects."/work/repo"]\ntrust_level = "trusted"\n', "/work/repo", file) is None

    # Windows case-insensitive trust check
    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setattr(trust.os.path, "normcase", ntpath.normcase)
    assert trust.set_codex_trust('[projects."C:\\\\Users\\\\Me\\\\Repo"]\ntrust_level = "trusted"\n',
                                 "c:\\users\\me\\repo", file) is None
