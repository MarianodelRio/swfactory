"""Tests for the AgentProvider registry and provider identity/install metadata."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from launcher_support import make_run

from swfactory.adapters import agents as agent_providers
from swfactory.adapters import names
from swfactory.adapters.agents import PROVIDERS, AgentProvider, find, get
from swfactory.adapters.agents import commands as agents
from swfactory.adapters.agents.antigravity import Antigravity
from swfactory.adapters.agents.base import EventOutcome
from swfactory.adapters.agents.claude import Claude
from swfactory.adapters.agents.codex import Codex
from swfactory.adapters.agents.grok import Grok
from swfactory.app.agents import events as agent_events
from swfactory.core.output import EXIT_USAGE, FactoryError
from swfactory.store import config, runs


def test_registry_order_and_names() -> None:
    assert agent_providers.names() == ("claude", "codex", "antigravity", "grok")
    assert config.AGENT_NAMES == ("claude", "codex", "antigravity", "grok")
    assert [type(p) for p in PROVIDERS] == [Claude, Codex, Antigravity, Grok]
    assert all(isinstance(p, AgentProvider) for p in PROVIDERS)


def test_get_and_find() -> None:
    for name in ("claude", "codex", "antigravity", "grok"):
        provider = get(name)
        assert provider.name == name
        assert find(name) is provider

    assert find("unknown") is None
    with pytest.raises(FactoryError) as exc:
        get("unknown")
    assert exc.value.code == "unknown_provider"
    assert exc.value.exit_code == EXIT_USAGE


def test_base_defaults_are_nothing() -> None:
    base = AgentProvider()
    assert base.name == ""
    assert base.label == ""
    assert base.program == ""
    assert base.env_var == ""


def test_provider_identity_and_labels() -> None:
    claude = get("claude")
    assert (claude.name, claude.label, claude.program, claude.env_var) == (
        "claude", "Claude", "claude", "SWFACTORY_CLAUDE",
    )
    codex = get("codex")
    assert (codex.name, codex.label, codex.program, codex.env_var) == (
        "codex", "Codex", "codex", "SWFACTORY_CODEX",
    )
    agy = get("antigravity")
    assert (agy.name, agy.label, agy.program, agy.env_var) == (
        "antigravity", "Antigravity", "agy", "SWFACTORY_ANTIGRAVITY",
    )
    grok = get("grok")
    assert (grok.name, grok.label, grok.program, grok.env_var) == (
        "grok", "Grok", "grok", "SWFACTORY_GROK",
    )
    assert names.NAMES == {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity", "grok": "Grok"}
    assert config.AGENT_PROGRAMS == {"antigravity": "agy"}


def test_command_uses_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SWFACTORY_ANTIGRAVITY", json.dumps([sys.executable, "fake-agy"]))
    assert get("antigravity").command() == [sys.executable, "fake-agy"]
    assert agents.program("antigravity") == [sys.executable, "fake-agy"]


@pytest.mark.integration
def test_probe_version_uses_provider_program_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "fake_agy.py"
    script.write_text("import sys; print('agy 1.2.3')\n", encoding="utf-8")
    monkeypatch.setenv("SWFACTORY_ANTIGRAVITY", json.dumps([sys.executable, str(script)]))
    assert get("antigravity").probe_version(timeout=5.0) == {"found": True, "version": "1.2.3"}


def test_base_launch_and_hook_defaults_are_nothing(tmp_path: Path) -> None:
    base = AgentProvider()
    assert base.chooses_session_id is False
    assert base.supports_mcp is False
    assert base.local_models() is None
    assert base.launch_args("go", "m", "high", "sid") == ["go"]
    assert base.resume_args("sid", "go", "m", "high", "/w") == ["go"]
    assert base.prompt_note("lead") is None
    assert base.prompt_note("reviewer") is None
    assert base.hook_settings(["swfactory"], False, state=tmp_path, cwd="/w") is None
    assert base.prepare_launch(tmp_path, ["swfactory"], False) is None
    assert base.warnings(["missing"], tmp_path) == []


def test_provider_launch_flags_notes_and_warnings(tmp_path: Path) -> None:
    claude = get("claude")
    codex = get("codex")
    agy = get("antigravity")

    grok = get("grok")
    assert (claude.chooses_session_id, codex.chooses_session_id, agy.chooses_session_id,
            grok.chooses_session_id) == (True, False, False, True)
    assert (claude.supports_mcp, codex.supports_mcp, agy.supports_mcp, grok.supports_mcp) == (True, False, False, False)
    assert grok.supports_prompt_file is True and not claude.supports_prompt_file

    assert agy.prompt_note("lead") is not None
    assert "BypassSandbox: true" in (agy.prompt_note("lead") or "")
    assert agy.prompt_note("reviewer") is not None
    assert "BypassSandbox: true" in (agy.prompt_note("reviewer") or "")
    assert agy.prompt_note("designer") is not None
    assert "BypassSandbox: true" in (agy.prompt_note("designer") or "")
    assert agy.prompt_note("analyst") is not None
    assert "BypassSandbox: true" in (agy.prompt_note("analyst") or "")
    assert claude.prompt_note("lead") is None
    assert claude.prompt_note("designer") is None
    assert codex.prompt_note("reviewer") is None
    assert codex.prompt_note("analyst") is None

    assert agents.prompt_note("antigravity", "lead") == agy.prompt_note("lead")
    assert agents.warnings("claude", ["missing"], tmp_path) == [
        "agents.mcp: 'missing' was not found in .mcp.json and will be skipped",
    ]
    assert agents.warnings("codex", ["missing"], tmp_path) == []
    assert agents.warnings("antigravity", ["missing"], tmp_path) == []


def test_handle_event_base_and_antigravity(tmp_path: Path) -> None:
    run = make_run(tmp_path, tmp_path)
    base = AgentProvider()
    assert base.handle_event("Stop", {"last_assistant_message": "done"}) == EventOutcome(
        record=("Stop", {"last_assistant_message": "done"}),
    )
    assert agent_events.record_event(base, tmp_path, run["id"], "Stop", {"last_assistant_message": "done"}) is None
    assert (runs.read(tmp_path, run["id"]) or {})["last_message"] == "done"

    agy = get("antigravity")
    assert agy.handle_event("PreToolUse", {
        "toolCall": {"name": "run_command", "args": {"CommandLine": "swfactory design approve CHG-1"}},
    }) == EventOutcome(
        response={
            "decision": "force_ask",
            "reason": "Approving or rejecting a design needs the person's explicit permission.",
        },
        record=("PermissionRequest", {}),
    )
    assert agy.handle_event("SessionStart", {"conversationId": "c-1"}) == EventOutcome(
        record=("SessionStart", {"session_id": "c-1"}),
    )
    assert agent_events.record_event(agy, tmp_path, run["id"], "SessionStart", {"conversationId": "c-1"}) is None
    assert (runs.read(tmp_path, run["id"]) or {})["session_id"] == "c-1"


def test_base_conversation_and_tokens_defaults_are_empty(tmp_path: Path) -> None:
    base = AgentProvider()
    transcript = tmp_path / "t.jsonl"
    transcript.write_text('{"type": "assistant"}\n', encoding="utf-8")
    assert base.session_files(tmp_path, tmp_path, [], []) == ([], [])
    assert base.subagents(tmp_path, tmp_path) == []
    assert base.tokens(transcript) == {}
    assert base.helper_files({}, transcript) == ([], [])


def test_provider_helper_files(tmp_path: Path) -> None:
    transcript = tmp_path / "lead.jsonl"
    transcript.write_text('{"a": 1}\n{"b": 2}\n', encoding="utf-8")
    sub = tmp_path / "lead" / "subagents" / "agent-a1.jsonl"
    sub.parent.mkdir(parents=True)
    sub.write_text('{"a": 3}\n', encoding="utf-8")

    assert get("claude").helper_files({"subagents": [{"id": "a1"}, {"id": "missing"}]}, transcript) == (
        [sub],
        ["a helper's session was not found"],
    )
    assert get("codex").helper_files({"subagents": [{"id": "a1"}]}, transcript) == (
        [],
        ["a Codex helper's tokens are not counted"],
    )
    assert get("codex").helper_files({"subagents": []}, transcript) == ([], [])
    assert get("antigravity").helper_files({"subagents": [{"id": "a1"}]}, transcript) == ([], [])

def test_base_trust_defaults_are_nothing(tmp_path: Path) -> None:
    base = AgentProvider()
    assert base.trust_id == ""
    assert base.requires_trust_dir is False
    assert base.trust_files([]) == []
    assert base.trust_key(tmp_path) == ""
    assert base.edit_trust(None, "/work/repo", tmp_path / "cfg") is None
    assert base.trust_fix_hint(tmp_path) == ""


def test_provider_trust_methods(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    claude = get("claude")
    codex = get("codex")
    agy = get("antigravity")

    assert (claude.trust_id, codex.trust_id, agy.trust_id) == ("trust-claude", "trust-codex", "")
    assert (claude.requires_trust_dir, codex.requires_trust_dir, agy.requires_trust_dir) == (True, False, False)

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-cfg"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    assert claude.trust_files([]) == [tmp_path / "claude-cfg" / ".claude.json"]
    assert codex.trust_files([]) == [tmp_path / "codex-home" / "config.toml"]
    assert agy.trust_files([str(tmp_path / "other")]) == []

    repo = tmp_path / "repo"
    assert claude.trust_key(repo) == repo.as_posix()
    assert agy.trust_key(repo) == ""
    assert ".claude.json" in claude.trust_fix_hint(repo)
    assert "config.toml" in codex.trust_fix_hint(repo)
    assert agy.trust_fix_hint(repo) == ""

    assert claude.edit_trust(None, "/work/repo", tmp_path / ".claude.json") is not None
    assert codex.edit_trust(None, "/work/repo", tmp_path / "config.toml") is not None
    assert agy.edit_trust(None, "/work/repo", tmp_path / "x") is None


def test_base_discovery_and_limit_defaults_are_nothing(tmp_path: Path) -> None:
    base = AgentProvider()
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    assert base.home_dir(tmp_path) is None
    assert base.has_sessions(tmp_path) is False
    assert base.limit_sessions(tmp_path, tmp_path, {}, 0.0) == []
    assert base.limit_window("You've hit your weekly limit", now, None) is None


def test_provider_discovery_homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CODEX_HOME", raising=False)
    home = tmp_path / "home"
    assert get("claude").home_dir(home) == home / ".claude"
    assert get("codex").home_dir(home) == home / ".codex"
    assert get("antigravity").home_dir(home) == home / ".gemini" / "antigravity-cli"
    assert get("grok").home_dir(home) == home / ".grok"

    for name in ("claude", "codex", "antigravity", "grok"):
        assert get(name).has_sessions(home) is False

    (home / ".claude" / "projects").mkdir(parents=True)
    (home / ".codex" / "sessions").mkdir(parents=True)
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (home / ".grok" / "sessions").mkdir(parents=True)
    for name in ("claude", "codex", "antigravity", "grok"):
        assert get(name).has_sessions(home) is True

    custom = tmp_path / "custom-codex"
    monkeypatch.setenv("CODEX_HOME", str(custom))
    assert get("codex").home_dir(home) == custom


def test_provider_limit_window_and_antigravity_sessions(tmp_path: Path) -> None:
    seen = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    assert get("claude").limit_window("You've hit your limit", seen, None) == "session"
    assert get("claude").limit_window("Weekly limit reached", seen, None) == "weekly"
    assert get("codex").limit_window("You've hit your usage limit", seen, None) == "session"
    assert get("codex").limit_window("You've hit your weekly limit", seen, None) == "weekly"
    assert get("antigravity").limit_window("Individual quota reached", seen, seen + timedelta(hours=2)) == "session"
    assert get("antigravity").limit_window("Individual quota reached", seen, seen + timedelta(hours=6)) == "weekly"

    task_runs = [
        {"id": "r1", "provider": "antigravity", "attempt": 1, "last_event_at": "2026-12-25T12:05:00Z",
         "agent_state": "limited", "last_message": "Individual quota reached", "session_id": "conv-1"},
        {"id": "r2", "provider": "claude", "attempt": 1, "last_event_at": "2026-12-25T12:06:00Z",
         "agent_state": "limited", "last_message": "ignored"},
    ]
    found = get("antigravity").limit_sessions(tmp_path, tmp_path, {}, 0.0, task_runs=task_runs, attempt=1)
    assert len(found) == 1
    assert found[0]["id"] == "conv-1"
    assert found[0]["provider"] == "antigravity"
    assert found[0]["limit"] == "Individual quota reached"


def test_base_usage_and_model_defaults_are_nothing() -> None:
    base = AgentProvider()
    assert base.usage_args == ()
    assert base.usage_source is None
    assert base.usage_windows({"command": {"data": {"groups": []}}}) == {}
    assert base.local_usage(Path("/nonexistent"), {}) is None
    assert base.accepts_catalog_model("anything") is True
    assert base.complete_model("opus 5.5") is None
    assert base.resolve_unlisted_model("opus", None, []) is None


def test_provider_usage_and_model_methods() -> None:
    claude = get("claude")
    codex = get("codex")
    agy = get("antigravity")

    assert (claude.usage_args, claude.usage_source) == ((), None)
    assert (codex.usage_args, codex.usage_source) == ((), "sessions")
    assert (agy.usage_args, agy.usage_source) == (("usage", "--json"), "agy")
    assert agy.usage_windows({
        "command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
            {"window": "5h", "remaining_fraction": 0.75},
        ]}]}}
    }) == {"session": {"used_percent": 25, "resets_at": None}, "weekly": None}

    assert claude.accepts_catalog_model("claude-opus-4-6") is True
    assert codex.accepts_catalog_model("gpt-5") is True
    assert agy.accepts_catalog_model("gemini-4-neon") is True
    assert agy.accepts_catalog_model("claude-opus-4-6") is False

    assert claude.complete_model("Opus 5.5") == "claude-opus-5-5"
    assert codex.complete_model("Sol 6.1") == "gpt-6.1-sol"
    assert agy.complete_model("Neon 4") == "gemini-4-neon"

    assert claude.resolve_unlisted_model("Opus", None, []) == "opus"
    assert agy.resolve_unlisted_model(
        "gemini-4-neon-medium", None, [{"id": "gemini-4-neon", "efforts": ["medium"]}]
    ) == "gemini-4-neon-medium"
    assert agy.resolve_unlisted_model(
        "gemini-4-neon-medium", "medium", [{"id": "gemini-4-neon", "efforts": ["medium"]}]
    ) == "gemini-4-neon-medium"
    with pytest.raises(FactoryError) as conflict:  # agy refuses a suffixed id next to another effort
        agy.resolve_unlisted_model("gemini-4-neon-medium", "low", [{"id": "gemini-4-neon", "efforts": ["medium"]}])
    assert conflict.value.code == "effort_conflict"


def test_base_init_defaults_are_nothing(tmp_path: Path) -> None:
    base = AgentProvider()
    assert base.supports_effort is True
    assert base.permission_warnings(tmp_path, tmp_path) == []
    assert base.repo_settings_file is None
    assert base.repo_settings_defaults == {}
    assert base.read_repo_settings("{}") == {}
    assert base.init_templates == {}
    assert base.init_warnings == ()
    plan = base.plan_install(lambda _: None, {})
    assert plan.writes == ()
    assert plan.respect == ()
    assert plan.warnings == ()


def test_provider_init_and_warning_methods(tmp_path: Path) -> None:
    claude = get("claude")
    codex = get("codex")
    agy = get("antigravity")

    assert (claude.supports_effort, codex.supports_effort, agy.supports_effort) == (True, True, True)

    root = tmp_path / "repo"
    home = tmp_path / "home"
    (root / ".claude").mkdir(parents=True)
    (root / ".claude" / "settings.json").write_text(
        json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}), encoding="utf-8",
    )
    assert len(claude.permission_warnings(root, home)) == 1
    assert codex.permission_warnings(root, home) == []
    assert agy.permission_warnings(root, home) == []

    assert claude.repo_settings_file == ".claude/settings.json"
    assert claude.read_repo_settings('{"env": {"A": "1"}}') == {"A": "1"}
    assert codex.repo_settings_file == ".codex/config.toml"
    assert codex.read_repo_settings('model_verbosity = "low"\n') == {"model_verbosity": "low"}
    assert agy.repo_settings_file is None

    assert codex.init_templates == {".codex/rules/factory.rules": "codex/factory.rules"}
    assert any(".codex/rules/factory.rules" in w for w in codex.init_warnings)
    assert claude.init_templates == {}
    assert agy.init_templates == {}

    c_plan = claude.plan_install(lambda _: None, {"BASH_MAX_OUTPUT_LENGTH": "12000"})
    assert len(c_plan.writes) == 1
    assert c_plan.writes[0][0] == ".claude/settings.json"
    assert "Bash(swfactory design approve:*)" in c_plan.writes[0][1]
    assert "BASH_MAX_OUTPUT_LENGTH" in c_plan.writes[0][1]

    x_plan = codex.plan_install(lambda _: "model = 'x'\n", {"model_verbosity": "low"})
    assert x_plan.writes == ((".codex/config.toml", 'model_verbosity = "low"\nmodel = \'x\'\n',
                              "quieter, cheaper agent sessions"),)
    assert x_plan.warnings == (".codex/config.toml loads only if this project is trusted in Codex",)
    assert codex.plan_install(lambda _: None, {}).writes == ()

    a_plan = agy.plan_install(lambda _: None, {})
    assert len(a_plan.writes) == 1
    assert a_plan.writes[0][0] == ".agents/hooks.json"
    assert "swfactory-approvals" in a_plan.writes[0][1]


def test_codex_has_sessions_in_an_account_home(tmp_path):
    from swfactory.adapters.agents import get

    accounts = {"codex": {"accounts": [{"home": str(tmp_path / "acc")}]}}
    assert get("codex").has_sessions(tmp_path / "home", accounts) is False
    (tmp_path / "acc" / "sessions").mkdir(parents=True)
    assert get("codex").has_sessions(tmp_path / "home", accounts) is True
    assert get("codex").has_sessions(tmp_path / "home") is False


def test_codex_homes_union_and_dedupe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from swfactory.adapters.agents.codex import codex_homes

    home = tmp_path / "home"
    default = home / ".codex"
    custom = tmp_path / "custom-codex"
    acc = tmp_path / "acc-codex"
    accounts = {"codex": {"accounts": [{"home": str(acc)}, {"home": str(custom)}]}}

    monkeypatch.delenv("CODEX_HOME", raising=False)
    assert codex_homes(home, {}) == [default]
    assert codex_homes(home, {"codex": {"accounts": [{"home": str(acc)}]}}) == [default, acc]

    monkeypatch.setenv("CODEX_HOME", str(custom))
    assert codex_homes(home, accounts) == [default, custom, acc]

    monkeypatch.setenv("CODEX_HOME", str(default))
    assert codex_homes(home, {"codex": {"accounts": [{"home": str(default)}]}}) == [default]

    default.mkdir(parents=True)
    link = tmp_path / "link-codex"
    try:
        link.symlink_to(default, target_is_directory=True)
    except OSError:
        return
    monkeypatch.setenv("CODEX_HOME", str(link))
    assert codex_homes(home, {}) == [default]


def test_custom_codex_home_is_indexed_and_listed_in_sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from swfactory.adapters.agents.codex import _index_cache, build_index, sessions

    _index_cache.clear()
    custom = tmp_path / "custom-codex"
    workspace = tmp_path / "repo"
    rollout = custom / "sessions" / "2026" / "12" / "30" / "rollout-parent.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": "parent", "cwd": str(workspace), "source": "cli"}})
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(custom))
    assert [row["id"] for row in build_index(tmp_path / "home")] == ["parent"]
    assert [row["id"] for row in sessions(tmp_path / "home", workspace)] == ["parent"]


def test_codex_homes_reads_the_host_accounts_once_a_minute(tmp_path, monkeypatch):
    from swfactory.adapters import hosts
    from swfactory.adapters.agents import codex

    asked = []
    account = tmp_path / "account"
    monkeypatch.setattr(hosts, "accounts",
                        lambda: asked.append(1) or {"codex": {"accounts": [{"id": "a", "home": str(account)}]}})
    clock = [100.0]
    monkeypatch.setattr(codex.time, "monotonic", lambda: clock[0])
    monkeypatch.delenv("CODEX_HOME")
    assert codex.codex_homes(tmp_path) == [tmp_path / ".codex", account]
    assert codex.codex_homes(tmp_path) == [tmp_path / ".codex", account]
    assert len(asked) == 1  # a board refresh asks for every task: one subprocess, not one per task
    clock[0] += codex.ACCOUNT_SECONDS + 1
    codex.codex_homes(tmp_path)
    assert len(asked) == 2
    assert codex.codex_homes(tmp_path, {}) == [tmp_path / ".codex"]  # accounts already read: no host call
    assert len(asked) == 2
