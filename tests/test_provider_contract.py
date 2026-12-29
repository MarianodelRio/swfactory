"""Contract tests for AgentProvider implementations and a minimal fake provider."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import cli, set_home
from launcher_support import make_run

from swfactory.adapters import agents as agent_providers
from swfactory.adapters.agents import PROVIDERS, AgentProvider
from swfactory.adapters.agents import commands as agents
from swfactory.adapters.agents.base import EventOutcome, RepoPlan
from swfactory.app import limits, tokens
from swfactory.app.task_context import Context
from swfactory.board import collect
from swfactory.core import system
from swfactory.store import config
from swfactory.store.state import TaskStore


class FakeAgent(AgentProvider):
    """Minimal provider relying entirely on AgentProvider base defaults."""

    name = "fakeagent"
    label = "FakeAgent"
    program = "fakeagent"
    env_var = "SWFACTORY_FAKEAGENT"


@pytest.fixture(autouse=True)
def isolated_provider_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    set_home(monkeypatch, home)
    monkeypatch.setattr(system, "WINDOWS", False)
    for var in (
        "SWFACTORY_CLAUDE",
        "SWFACTORY_CODEX",
        "SWFACTORY_ANTIGRAVITY",
        "SWFACTORY_FAKEAGENT",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    return home


# --- 1. Contract tests over every registered provider -------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("provider", PROVIDERS, ids=lambda p: p.name)
def test_provider_identity_and_discovery_contract(
    provider: AgentProvider,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    assert isinstance(provider.name, str) and provider.name
    assert isinstance(provider.label, str) and provider.label
    assert isinstance(provider.program, str) and provider.program
    assert isinstance(provider.env_var, str) and provider.env_var
    assert isinstance(provider.chooses_session_id, bool)
    assert isinstance(provider.supports_mcp, bool)
    assert isinstance(provider.supports_effort, bool)
    assert isinstance(provider.installs_first, bool)

    cmd = provider.command()
    assert isinstance(cmd, list) and cmd and all(isinstance(part, str) for part in cmd)

    script = tmp_path / "fake_agent.py"
    script.write_text("print('agent 1.2.3')\n", encoding="utf-8")
    monkeypatch.setenv(provider.env_var, json.dumps([sys.executable, str(script)]))
    probed = provider.probe_version(timeout=5.0)
    assert isinstance(probed, dict)
    assert probed.get("found") is True

    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}" if name == provider.program else None)
    assert provider.installed() is True

    p_home = provider.home_dir(home)
    assert p_home is None or isinstance(p_home, Path)
    assert provider.has_sessions(home) is False


@pytest.mark.parametrize("provider", PROVIDERS, ids=lambda p: p.name)
def test_provider_launch_hooks_and_events_contract(
    provider: AgentProvider,
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    state = tmp_path / "state"
    launch = provider.launch_args("hello prompt", None, None, "sid-1", cwd=tmp_path)
    assert isinstance(launch, list) and all(isinstance(arg, str) for arg in launch)
    assert "hello prompt" in launch

    resumed = provider.resume_args("sid-1", "continue prompt", None, None, str(tmp_path))
    assert isinstance(resumed, list) and all(isinstance(arg, str) for arg in resumed)
    assert "continue prompt" in resumed

    for role in ("lead", "reviewer", "designer", "analyst"):
        note = provider.prompt_note(role)
        assert note is None or isinstance(note, str)

    warn = provider.warnings("all", tmp_path)
    assert isinstance(warn, list) and all(isinstance(item, str) for item in warn)

    for is_windows in (False, True):
        settings = provider.hook_settings(["swfactory"], is_windows, state=state, cwd=str(tmp_path), home=home)
        assert settings is None or isinstance(settings, str) or (
            isinstance(settings, list) and all(isinstance(item, str) for item in settings)
        )

    assert provider.prepare_launch(state, ["swfactory"], False) is None
    assert isinstance(provider.answers_without_run, tuple)

    handled = provider.handle_event("Stop", {"last_assistant_message": "done"})
    assert isinstance(handled, EventOutcome)
    assert handled.response is None or isinstance(handled.response, dict)
    assert handled.record is None or (isinstance(handled.record, tuple) and len(handled.record) == 2)


@pytest.mark.parametrize("provider", PROVIDERS, ids=lambda p: p.name)
def test_provider_conversation_tokens_and_limits_contract(
    provider: AgentProvider,
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    transcript = tmp_path / "session.jsonl"
    transcript.write_text('{"type": "assistant"}\n', encoding="utf-8")

    entries = provider.transcript_entries(transcript)
    assert isinstance(entries, list) and all(isinstance(item, dict) for item in entries)
    assert provider.transcript_entries(tmp_path / "missing.jsonl") == []

    roots, children = provider.session_files(home, tmp_path, [], [])
    assert isinstance(roots, list) and isinstance(children, list)

    subs = provider.subagents(home, tmp_path)
    assert isinstance(subs, list) and all(isinstance(item, dict) for item in subs)

    counted = provider.tokens(transcript)
    assert isinstance(counted, dict)
    assert all(isinstance(k, str) and isinstance(v, (int, float)) and v >= 0 for k, v in counted.items())

    run = make_run(tmp_path, tmp_path, provider=provider.name)
    helpers, lost = provider.helper_files(run, transcript)
    assert isinstance(helpers, list) and isinstance(lost, list)

    found_limits = provider.limit_sessions(home, tmp_path, {}, 0.0)
    assert isinstance(found_limits, list)

    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    window = provider.limit_window("You've hit your weekly limit", now, None)
    assert window is None or window in ("session", "weekly")

    assert isinstance(provider.usage_args, tuple)
    assert provider.usage_source is None or isinstance(provider.usage_source, str)
    assert isinstance(provider.usage_windows({}), dict)


@pytest.mark.parametrize("provider", PROVIDERS, ids=lambda p: p.name)
def test_provider_trust_models_and_init_contract(
    provider: AgentProvider,
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    assert isinstance(provider.trust_id, str)
    assert isinstance(provider.requires_trust_dir, bool)
    t_files = provider.trust_files([])
    assert isinstance(t_files, list) and all(isinstance(path, Path) for path in t_files)

    t_key = provider.trust_key(repo_dir)
    assert isinstance(t_key, str)
    if t_key:
        edited = provider.edit_trust(None, t_key, tmp_path / "trust-config")
        assert edited is None or isinstance(edited, str)
    assert isinstance(provider.trust_fix_hint(repo_dir), str)

    assert isinstance(provider.accepts_catalog_model("some-model-id"), bool)
    completed = provider.complete_model("opus 5.5")
    assert completed is None or isinstance(completed, str)
    resolved = provider.resolve_unlisted_model("opus", None, [])
    assert resolved is None or isinstance(resolved, str)

    assert provider.repo_settings_file is None or isinstance(provider.repo_settings_file, str)
    assert isinstance(provider.init_warnings, tuple)
    assert isinstance(provider.permission_warnings(repo_dir, home), list)
    assert isinstance(provider.read_repo_settings(""), dict)

    plan = provider.plan_install(lambda _: None, {})
    assert isinstance(plan, RepoPlan)
    assert isinstance(plan.writes, tuple)
    assert all(
        isinstance(item, tuple) and len(item) == 3 and all(isinstance(s, str) for s in item)
        for item in plan.writes
    )
    assert isinstance(plan.respect, tuple)
    assert all(
        isinstance(item, tuple) and len(item) == 2 and all(isinstance(s, str) for s in item)
        for item in plan.respect
    )
    assert isinstance(plan.warnings, tuple)
    assert all(isinstance(item, str) for item in plan.warnings)


# --- 2. Fake provider proves base defaults work across swfactory ---------------------------------


@pytest.fixture()
def fake_provider(monkeypatch: pytest.MonkeyPatch) -> FakeAgent:
    fake = FakeAgent()
    updated = (*agent_providers.PROVIDERS, fake)
    monkeypatch.setattr(agent_providers, "PROVIDERS", updated)
    monkeypatch.setattr(agent_providers, "_BY_NAME", {p.name: p for p in updated})
    monkeypatch.setattr(config, "AGENT_NAMES", agent_providers.names())
    monkeypatch.setattr(config, "AGENTS", ("", *agent_providers.names()))
    return fake


def test_fake_provider_registry_and_agents_facade(fake_provider: FakeAgent, tmp_path: Path) -> None:
    assert "fakeagent" in agent_providers.names()
    assert "fakeagent" in config.AGENT_NAMES
    assert agent_providers.get("fakeagent") is fake_provider
    assert agent_providers.find("fakeagent") is fake_provider

    assert agents.prompt_note("fakeagent", "lead") is None
    assert agents.warnings("fakeagent", "all", tmp_path) == []
    assert agents.launch_argv("fakeagent", "go", None, None, "sid-1") == ["fakeagent", "go"]
    assert agents.resume_argv("fakeagent", "sid-1", "go", None, None, str(tmp_path)) == ["fakeagent", "go"]
    assert agents.hook_settings("fakeagent", ["swfactory"], False) is None


def test_fake_provider_board_usage_and_sources(
    fake_provider: FakeAgent,
    repo: Any,
    tmp_path: Path,
) -> None:
    store = TaskStore(repo.root / ".factory" / "state")
    ctx = Context(repo.root, store)
    ctx.use_base("main")
    ctx.use_accounts({})
    data = collect.collect(ctx, tmp_path / "home", fetch_antigravity=False)

    assert data["sources"]["fakeagent"] == "unavailable"
    fake_usage = [entry for entry in data["usage"] if entry["provider"] == "fakeagent"]
    assert fake_usage == [{
        "provider": "fakeagent",
        "session": None,
        "weekly": None,
        "source": None,
        "as_of": None,
        "usage_status": "not_available",
    }]


def test_fake_provider_init_plan_produces_no_writes(
    fake_provider: FakeAgent,
    repo: Any,
    fake_orca: Any,
    fake_gh: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo.root)
    code, out = cli(capsys, "init", "--plan")
    assert code == 0, out
    data = out["data"]

    created_paths = {item["path"] for item in data["create"]}
    assert not any("fakeagent" in path for path in created_paths)
    assert not any(item["agent"] == "fakeagent" for item in data["trust"])
    for group in data["agent_settings"]:
        assert not any("fakeagent" in path for path in group["files"])


def test_fake_provider_limits_tokens_and_sessions_do_not_crash(
    fake_provider: FakeAgent,
    repo: Any,
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    store = TaskStore(repo.root / ".factory" / "state")
    ctx = Context(repo.root, store)
    ctx.use_base("main")
    ctx.use_accounts({})

    record: dict[str, Any] = {
        "task": "CHG-0001-01",
        "workspace": {"path": str(repo.root)},
        "attempts": [{"id": 1, "started_at": "2026-12-25T10:00:00Z"}],
        "review_runs": [],
    }
    assert limits.scan(record, ctx, home) == []
    assert limits.evaluate(record, ctx, []) is None

    transcript = tmp_path / "fake.jsonl"
    transcript.write_text('{"type": "assistant"}\n', encoding="utf-8")
    make_run(store.root, repo.root, provider="fakeagent", transcript_path=str(transcript))

    assert tokens.file_tokens("fakeagent", transcript) is None
    task_tokens = tokens.for_task(store.root, "CHG-0012-01")
    assert task_tokens["total"]["tokens"] is None
    assert task_tokens["roles"]["lead"]["unknown"] == ["session not found or without token counts"]

    assert fake_provider.session_files(home, repo.root, [], []) == ([], [])


@pytest.mark.unit
def test_session_roots_are_part_of_the_port(tmp_path: Path) -> None:
    assert FakeAgent().session_roots(tmp_path) == []
    assert tmp_path / ".claude" / "projects" in agent_providers.get("claude").session_roots(tmp_path, {})
