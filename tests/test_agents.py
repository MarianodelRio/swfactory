"""Command lines per provider."""

import json
import sys

import pytest

from swfactory.adapters.agents import commands as agents
from swfactory.core.output import FactoryError


@pytest.fixture(autouse=True)
def plain_programs(monkeypatch):
    monkeypatch.setattr("swfactory.core.system.WINDOWS", False)
    for name in ("SWFACTORY_CLAUDE", "SWFACTORY_CODEX", "SWFACTORY_ANTIGRAVITY"):
        monkeypatch.delenv(name, raising=False)


def test_claude_launch():
    assert agents.launch_argv("claude", "go", "opus", "high", "sid-1") == [
        "claude", "--session-id", "sid-1", "--model", "opus", "--effort", "high", "--", "go"]
    assert agents.launch_argv("claude", "go", None, None, "sid-1") == ["claude", "--session-id", "sid-1", "--", "go"]
    assert agents.launch_argv("claude", "go", "opus", None, "s", '{"hooks": {}}') == [
        "claude", "--session-id", "s", "--model", "opus", "--settings", '{"hooks": {}}', "--", "go"]


def test_claude_resume():
    assert agents.resume_argv("claude", "sid-1", "continue", "opus", "high", "/w") == [
        "claude", "--resume", "sid-1", "--model", "opus", "--effort", "high", "--", "continue"]
    assert agents.resume_argv("claude", "sid-1", "continue", None, None, "/w", "{}") == [
        "claude", "--resume", "sid-1", "--settings", "{}", "--", "continue"]


def test_codex_launch_ignores_the_session_id():
    assert agents.launch_argv("codex", "go", "gpt-5", "high", "ignored") == [
        "codex", "-m", "gpt-5", "-c", 'model_reasoning_effort="high"', "go"]
    assert agents.launch_argv("codex", "go", None, None, None, ["-c", "hooks.x=1"]) == [
        "codex", "-c", "hooks.x=1", "go"]


def test_codex_resume():
    assert agents.resume_argv("codex", "sid-9", "continue", "gpt-5", "low", "/w") == [
        "codex", "resume", "sid-9", "-C", "/w", "-m", "gpt-5", "-c", 'model_reasoning_effort="low"', "continue"]


@pytest.mark.parametrize("provider", ["claude", "codex", "antigravity"])
@pytest.mark.parametrize("sid", [None, ""])
def test_resume_without_a_session_is_an_error(provider, sid):
    with pytest.raises(FactoryError) as exc:
        agents.resume_argv(provider, sid, "continue", None, None, "/w")
    assert exc.value.code == "session_unknown"


def test_unknown_provider():
    with pytest.raises(FactoryError):
        agents.launch_argv("gemini", "go", None, None, None)


def test_program_comes_from_the_override(monkeypatch):
    monkeypatch.setenv("SWFACTORY_CLAUDE", json.dumps([sys.executable, "fake agent"]))
    assert agents.launch_argv("claude", "go", None, None, "s")[:2] == [sys.executable, "fake agent"]


SPACED = ["/opt/my tools/python3", "-m", "swfactory"]
WINDOWS_PROGRAM = ["C:\\Program Files\\Python\\python.exe", "-m", "swfactory"]


def claude_hooks(*args, **kwargs):
    return json.loads(agents.hook_settings("claude", *args, **kwargs))["hooks"]


def test_claude_hooks_cover_the_events_and_skip_pretooluse():
    hooks = claude_hooks(SPACED, windows=False)
    assert tuple(hooks) == agents.CLAUDE_EVENTS and "PreToolUse" not in hooks
    for event in ("SubagentStart", "SubagentStop", "StopFailure", "PermissionRequest", "Notification"):
        assert event in hooks
    assert hooks["Stop"] == [{"hooks": [{"type": "command", "command": "'/opt/my tools/python3' -m swfactory "
                                         "agent-event Stop", "timeout": 10}]}]


def test_claude_hook_command_is_one_posix_shell_command_that_round_trips():
    import shlex

    hostile = ["/tmp/it's here/$HOME `x`/python", "-m", "swfactory"]
    for event, groups in claude_hooks(hostile, windows=False).items():
        hook = groups[0]["hooks"][0]
        assert "shell" not in hook
        assert shlex.split(hook["command"]) == [*hostile, "agent-event", event]


def test_claude_hook_command_on_windows_is_powershell():
    for event, groups in claude_hooks(WINDOWS_PROGRAM, windows=True).items():
        hook = groups[0]["hooks"][0]
        assert hook["shell"] == "powershell"
        assert hook["command"] == f"& 'C:\\Program Files\\Python\\python.exe' '-m' 'swfactory' 'agent-event' '{event}'"
    curly = claude_hooks(["C:\\it\u2019s\\\u2018x\u201a\u201b.exe"], windows=True)["Stop"][0]["hooks"][0]["command"]
    assert curly == "& 'C:\\it\u2019\u2019s\\\u2018\u2018x\u201a\u201a\u201b\u201b.exe' 'agent-event' 'Stop'"
    quoted = claude_hooks(["C:\\Users\\O'Neil\\swfactory.exe"], windows=True)["Stop"][0]["hooks"][0]["command"]
    assert quoted == "& 'C:\\Users\\O''Neil\\swfactory.exe' 'agent-event' 'Stop'"


def codex_arguments(*args, **kwargs):
    arguments = agents.hook_settings("codex", *args, **kwargs)
    assert arguments[0] == "--dangerously-bypass-hook-trust"
    pairs = arguments[1:]
    assert pairs[::2] == ["-c"] * (len(pairs) // 2)
    return {pair.split("=", 1)[0].removeprefix("hooks."): pair for pair in pairs[1::2]}


def parse(pair):
    import tomllib

    return tomllib.loads(pair)["hooks"]


def test_codex_hooks_are_valid_toml_for_every_event():
    pairs = codex_arguments(SPACED, windows=False)
    assert tuple(pairs) == agents.CODEX_EVENTS and "PreToolUse" not in pairs and "Notification" not in pairs
    for event, pair in pairs.items():
        handler = parse(pair)[event][0]["hooks"][0]
        assert handler == {"type": "command", "command": f"'/opt/my tools/python3' -m swfactory agent-event {event}",
                           "timeout": 10}


def test_codex_hooks_on_windows_add_the_cmd_command_line():
    handler = parse(codex_arguments(WINDOWS_PROGRAM, windows=True)["Stop"])["Stop"][0]["hooks"][0]
    assert handler["commandWindows"] == '"C:\\Program Files\\Python\\python.exe" -m swfactory agent-event Stop'
    assert "commandWindows" not in parse(codex_arguments(WINDOWS_PROGRAM, windows=False)["Stop"])["Stop"][0]["hooks"][0]


def test_codex_hooks_escape_what_toml_needs_escaped():
    handler = parse(codex_arguments(['/a "b"/\\c'], windows=False)["Stop"])["Stop"][0]["hooks"][0]
    import shlex

    assert shlex.split(handler["command"]) == ['/a "b"/\\c', "agent-event", "Stop"]


def test_codex_can_write_the_factory_state_it_is_launched_with(tmp_path):
    state = tmp_path / ".factory" / "state"
    settings = agents.hook_settings("codex", SPACED, windows=False, state=state)
    assert settings[-2:] == ["--add-dir", str(state)]
    resume = agents.resume_argv("codex", "s", "go", None, None, "/w", settings)
    assert resume[resume.index("--add-dir") + 1] == str(state) and resume[-1] == "go"
    assert "--add-dir" not in agents.hook_settings("codex", SPACED, windows=False)


def test_hooks_for_an_unknown_provider_are_refused():
    with pytest.raises(FactoryError):
        agents.hook_settings("gemini", SPACED)


def test_codex_flags_and_hooks_come_through_launch_and_resume():
    settings = agents.hook_settings("codex", SPACED, windows=False)
    launch = agents.launch_argv("codex", "go", None, None, None, settings)
    assert launch[:2] == ["codex", "--dangerously-bypass-hook-trust"] and launch[-1] == "go"
    resume = agents.resume_argv("codex", "s", "go", None, None, "/w", settings)
    assert resume[:5] == ["codex", "resume", "s", "-C", "/w"] and "--dangerously-bypass-hook-trust" in resume


def test_the_program_that_runs_hooks_is_this_swfactory(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["pytest"])
    monkeypatch.setattr(agents.shutil, "which", lambda name: None)
    assert agents.swfactory_program() == [sys.executable, "-m", "swfactory"]


def test_antigravity_launch_and_resume(tmp_path):
    assert agents.launch_argv("antigravity", "go", "gemini-4-neon", "medium", "ignored",
                              ["--add-dir", str(tmp_path)]) == [
        "agy", "--model", "gemini-4-neon", "--effort", "medium", "--add-dir", str(tmp_path),
        "--prompt-interactive", "go"]
    assert agents.resume_argv("antigravity", "conv-9", "continue", "gemini-4-neon", "high", "/w",
                              ["--add-dir", str(tmp_path)]) == [
        "agy", "--conversation", "conv-9", "--model", "gemini-4-neon", "--effort", "high", "--add-dir", str(tmp_path),
        "--prompt-interactive", "continue"]


def test_claude_mcp_none_and_all():
    assert agents.launch_argv("claude", "go", None, None, "s", mcp="all") == [
        "claude", "--session-id", "s", "--", "go"]
    assert agents.launch_argv("claude", "go", None, None, "s", mcp="none") == [
        "claude", "--session-id", "s", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--", "go"]
    assert agents.resume_argv("claude", "s", "continue", None, None, "/w", mcp="none") == [
        "claude", "--resume", "s", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--", "continue"]


@pytest.mark.parametrize("mcp", ["all", "none", ["context7"]])
@pytest.mark.parametrize("prompt", ["go", "- a list item"])
def test_claude_prompt_is_the_only_argument_after_the_options(mcp, prompt):
    # `--mcp-config` takes several values: without `--` it swallows the prompt as another config file.
    launch = agents.launch_argv("claude", prompt, None, None, "s", mcp=mcp)
    resume = agents.resume_argv("claude", "s", prompt, None, None, "/w", mcp=mcp)
    assert launch[-2:] == ["--", prompt]
    assert resume[-2:] == ["--", prompt]


def test_claude_mcp_list_filters_repo_mcp_json_and_warns_on_missing(tmp_path):
    (tmp_path / ".mcp.json").write_text(json.dumps({
        "mcpServers": {
            "context7": {"command": "npx", "args": ["-y", "@upstash/context7-mcp"]},
            "unused": {"command": "echo"},
        }
    }), encoding="utf-8")

    argv = agents.launch_argv("claude", "go", None, None, "s", mcp=["context7"], cwd=tmp_path)
    idx = argv.index("--mcp-config")
    assert argv[idx - 1] == "--strict-mcp-config"
    assert json.loads(argv[idx + 1]) == {
        "mcpServers": {"context7": {"command": "npx", "args": ["-y", "@upstash/context7-mcp"]}}
    }

    resume = agents.resume_argv("claude", "s", "go", None, None, str(tmp_path), mcp=["context7", "missing"])
    r_idx = resume.index("--mcp-config")
    assert json.loads(resume[r_idx + 1]) == {
        "mcpServers": {"context7": {"command": "npx", "args": ["-y", "@upstash/context7-mcp"]}}
    }

    cfg_json, warnings = agents.mcp_config(["context7", "missing"], tmp_path)
    assert json.loads(cfg_json) == {
        "mcpServers": {"context7": {"command": "npx", "args": ["-y", "@upstash/context7-mcp"]}}
    }
    assert len(warnings) == 1 and "missing" in warnings[0]


def test_claude_mcp_list_without_mcp_json_warns_and_skips(tmp_path):
    argv = agents.launch_argv("claude", "go", None, None, "s", mcp=["context7"], cwd=tmp_path)
    idx = argv.index("--mcp-config")
    assert argv[idx - 1] == "--strict-mcp-config"
    assert argv[idx + 1] == '{"mcpServers":{}}'
    _, warnings = agents.mcp_config(["context7"], tmp_path)
    assert len(warnings) == 1 and "context7" in warnings[0]


@pytest.mark.parametrize("mcp", ["none", ["context7"]])
def test_codex_and_antigravity_ignore_mcp(tmp_path, mcp):
    assert agents.launch_argv("codex", "go", None, None, None, mcp=mcp, cwd=tmp_path) == ["codex", "go"]
    assert agents.resume_argv("codex", "s", "go", None, None, str(tmp_path), mcp=mcp) == [
        "codex", "resume", "s", "-C", str(tmp_path), "go"]
    assert agents.launch_argv("antigravity", "go", None, None, None, mcp=mcp, cwd=tmp_path) == [
        "agy", "--prompt-interactive", "go"]
    assert agents.resume_argv("antigravity", "c", "go", None, None, str(tmp_path), mcp=mcp) == [
        "agy", "--conversation", "c", "--prompt-interactive", "go"]
