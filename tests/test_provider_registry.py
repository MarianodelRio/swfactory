"""Tests for the AgentProvider registry and provider identity/install metadata."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from swfactory import agents, config, names
from swfactory.adapters import agents as agent_providers
from swfactory.adapters.agents import PROVIDERS, AgentProvider, find, get
from swfactory.adapters.agents.antigravity import Antigravity
from swfactory.adapters.agents.claude import Claude
from swfactory.adapters.agents.codex import Codex
from swfactory.output import EXIT_USAGE, FactoryError


def test_registry_order_and_names() -> None:
    assert agent_providers.names() == ("claude", "codex", "antigravity")
    assert config.AGENT_NAMES == ("claude", "codex", "antigravity")
    assert [type(p) for p in PROVIDERS] == [Claude, Codex, Antigravity]
    assert all(isinstance(p, AgentProvider) for p in PROVIDERS)


def test_get_and_find() -> None:
    for name in ("claude", "codex", "antigravity"):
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
    assert names.NAMES == {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity"}
    assert config.AGENT_PROGRAMS == {"antigravity": "agy"}


def test_command_uses_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SWFACTORY_ANTIGRAVITY", json.dumps([sys.executable, "fake-agy"]))
    assert get("antigravity").command() == [sys.executable, "fake-agy"]
    assert agents.program("antigravity") == [sys.executable, "fake-agy"]


def test_probe_version_uses_provider_program_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "fake_agy.py"
    script.write_text("import sys; print('agy 1.2.3')\n", encoding="utf-8")
    monkeypatch.setenv("SWFACTORY_ANTIGRAVITY", json.dumps([sys.executable, str(script)]))
    assert get("antigravity").probe_version(timeout=5.0) == {"found": True, "version": "1.2.3"}
