"""The allow rules Antigravity needs saved (only tmp files: the conftest points HOME into the test)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from swfactory.adapters.agents import get
from swfactory.app.init import trust

RULES = ["command(swfactory)", "command(git add)", "command(git commit)", "command(git switch)"]


def settings() -> Path:
    path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def target() -> trust.RuleTarget:
    return trust.RuleTarget("antigravity", settings())


def test_only_antigravity_needs_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "which", lambda name: name)
    assert [(t.agent, t.file) for t in trust.rule_targets()] == [("antigravity", settings())]
    assert get("antigravity").permission_rules == tuple(RULES)
    monkeypatch.setattr(trust, "which", lambda name: None)
    assert trust.rule_targets() == []


def test_apply_adds_only_the_missing_rules_and_keeps_the_rest() -> None:
    before = {"theme": "dark", "permissions": {"deny": ["command(rm)"], "allow": ["command(git add)", "other"]}}
    settings().write_text(json.dumps(before), encoding="utf-8")
    missing = [RULES[0], *RULES[2:]]
    assert trust.check_rules(target()) == (trust.UNTRUSTED, missing, None)
    backup = trust.apply_rules(target(), "T1")
    assert backup == "settings.json.swfactory-bak-T1"
    assert json.loads(settings().with_name(backup).read_text(encoding="utf-8")) == before
    assert json.loads(settings().read_text(encoding="utf-8")) == {
        "theme": "dark",
        "permissions": {"deny": ["command(rm)"], "allow": ["command(git add)", "other", *missing]}}
    assert trust.check_rules(target()) == (trust.TRUSTED, [], None)
    assert trust.apply_rules(target(), "T2") is None


def test_a_missing_file_is_created() -> None:
    assert trust.apply_rules(target(), "T1") == "settings.json"
    assert json.loads(settings().read_text(encoding="utf-8")) == {"permissions": {"allow": RULES}}


@pytest.mark.parametrize("text", ["{", "[]", '{"permissions": []}', '{"permissions": {"allow": "x"}}'])
def test_a_file_that_cannot_be_edited_safely_is_left_alone(text: str) -> None:
    settings().write_text(text, encoding="utf-8")
    state, missing, problem = trust.check_rules(target())
    assert (state, missing) == (trust.UNREADABLE, []) and problem
    with pytest.raises(trust.TrustError):
        trust.apply_rules(target(), "T1")
    assert settings().read_text(encoding="utf-8") == text


def test_agy_that_never_ran_has_no_folder_to_write_to() -> None:
    file = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    state, _, problem = trust.check_rules(trust.RuleTarget("antigravity", file))
    assert state == trust.UNREADABLE and "does not exist" in (problem or "")
    assert not file.parent.exists()
