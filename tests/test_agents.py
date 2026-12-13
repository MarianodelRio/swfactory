"""Command lines per provider."""

import json
import sys

import pytest

from swfactory import agents
from swfactory.output import FactoryError


@pytest.fixture(autouse=True)
def plain_programs(monkeypatch):
    monkeypatch.setattr("swfactory.system.WINDOWS", False)
    for name in ("SWFACTORY_CLAUDE", "SWFACTORY_CODEX"):
        monkeypatch.delenv(name, raising=False)


def test_claude_launch():
    assert agents.launch_argv("claude", "go", "opus", "high", "sid-1") == [
        "claude", "--session-id", "sid-1", "--model", "opus", "--effort", "high", "go"]
    assert agents.launch_argv("claude", "go", None, None, "sid-1") == ["claude", "--session-id", "sid-1", "go"]
    assert agents.launch_argv("claude", "go", "opus", None, "s", '{"hooks": {}}') == [
        "claude", "--session-id", "s", "--model", "opus", "--settings", '{"hooks": {}}', "go"]


def test_claude_resume():
    assert agents.resume_argv("claude", "sid-1", "continue", "opus", "high", "/w") == [
        "claude", "--resume", "sid-1", "--model", "opus", "--effort", "high", "continue"]
    assert agents.resume_argv("claude", "sid-1", "continue", None, None, "/w", "{}") == [
        "claude", "--resume", "sid-1", "--settings", "{}", "continue"]


def test_codex_launch_ignores_the_session_id():
    assert agents.launch_argv("codex", "go", "gpt-5", "high", "ignored") == [
        "codex", "-m", "gpt-5", "-c", 'model_reasoning_effort="high"', "go"]
    assert agents.launch_argv("codex", "go", None, None, None, ["-c", "hooks.x=1"]) == ["codex", "-c", "hooks.x=1", "go"]


def test_codex_resume():
    assert agents.resume_argv("codex", "sid-9", "continue", "gpt-5", "low", "/w") == [
        "codex", "resume", "sid-9", "-C", "/w", "-m", "gpt-5", "-c", 'model_reasoning_effort="low"', "continue"]


@pytest.mark.parametrize("provider", ["claude", "codex"])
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
