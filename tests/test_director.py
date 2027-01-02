"""Tests for the read-only Director (Slice D of #757/#758)."""

from __future__ import annotations

import json
import sys
from importlib import resources
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from swfactory.adapters import terminals
from swfactory.adapters.agents import commands as agents
from swfactory.app.task_context import Context
from swfactory.board.actions.spec import Params
from swfactory.core.output import FactoryError
from swfactory.domain import records
from swfactory.store import config, runs
from swfactory.store.state import TaskStore


def _make_ctx(tmp_path: Path, config_toml: str = '[agents]\nlead = "codex"\n') -> Context:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    factory_dir = repo / ".factory"
    factory_dir.mkdir(parents=True, exist_ok=True)
    (factory_dir / "config.toml").write_text(config_toml, encoding="utf-8")
    state_dir = factory_dir / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    store = TaskStore(state_dir)
    return Context(main_checkout=repo, store=store)


# --- 1. Role, config, and template ----------------------------------------------------------------


def test_director_role_and_subject_kind_in_records() -> None:
    assert "director" in records.RunRole.__args__  # type: ignore[attr-defined]
    assert "director" in records.RunSubjectKind.__args__  # type: ignore[attr-defined]


def test_config_director_override_default_and_validation(tmp_path: Path) -> None:
    assert "director" not in config.DEFAULTS["agents"]
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[agents]\nlead = "codex"\ndirector = "claude"\n', encoding="utf-8")
    loaded = config.load_config(cfg_path)
    assert loaded["agents"]["director"] == "claude"

    cfg_path.write_text('[agents]\ndirector = "unknown-agent"\n', encoding="utf-8")
    with pytest.raises(FactoryError) as exc:
        config.load_config(cfg_path)
    assert exc.value.code == "config_invalid"


def test_director_role_template_exists_and_states_read_only_rules() -> None:
    text = resources.files("swfactory").joinpath("templates/roles/director.md").read_text(encoding="utf-8")
    assert text.startswith("<!-- factory-template: roles/director@1 -->")
    for needle in (
        "swfactory status --json",
        "swfactory why",
        "swfactory task show",
        "ideas",
        "designs",
        "ID",
        "read-only",
    ):
        assert needle in text


# --- 2. Provider adapters read_only launch and resume args ---------------------------------------


def test_codex_read_only_launch_and_resume() -> None:
    launched = agents.launch_argv("codex", "ask", "gpt-5", "medium", None, read_only=True)
    resumed = agents.resume_argv("codex", "sid-1", "follow up", "gpt-5", "medium", "/repo", read_only=True)
    for argv in (launched, resumed):
        idx = argv.index("-s")
        assert argv[idx + 1] == "read-only"
    assert "-s" not in agents.launch_argv("codex", "ask", None, None, None)


def test_claude_read_only_launch_and_resume_merges_settings() -> None:
    hook_json = json.dumps({"hooks": {"Stop": []}})
    launched = agents.launch_argv("claude", "ask", None, None, "sid-1", hook_json, read_only=True)
    resumed = agents.resume_argv("claude", "sid-1", "follow up", None, None, "/repo", read_only=True)
    for argv in (launched, resumed):
        idx = argv.index("--settings")
        parsed = json.loads(argv[idx + 1])
        deny = parsed["permissions"]["deny"]
        allow = parsed["permissions"]["allow"]
        for tool in ("Edit", "Write", "NotebookEdit"):
            assert tool in deny
        assert any("swfactory" in rule and "--json" in rule for rule in allow)
        assert any("git log" in rule for rule in allow)
        assert any("git status" in rule for rule in allow)
        assert any("git diff" in rule for rule in allow)
        assert any("gh" in rule and "view" in rule for rule in allow)
        assert any("gh" in rule and "list" in rule for rule in allow)
    assert json.loads(launched[launched.index("--settings") + 1])["hooks"] == {"Stop": []}


def test_antigravity_read_only_launch_and_resume_merges_deny_rules(tmp_path: Path) -> None:
    hooks = ["--add-dir", str(tmp_path), "--settings", json.dumps({"trustedWorkspaces": [str(tmp_path)]})]
    launched = agents.launch_argv("antigravity", "ask", None, None, None, hooks, cwd=tmp_path, read_only=True)
    resumed = agents.resume_argv("antigravity", "conv-1", "follow up", None, None, str(tmp_path), read_only=True)
    for argv in (launched, resumed):
        idx = argv.index("--settings")
        parsed = json.loads(argv[idx + 1])
        deny = parsed["permissions"]["deny"]
        assert any(rule.startswith("write_file(") for rule in deny)
        assert "command(git push)" in deny
        assert "command(git commit)" in deny


def test_grok_read_only_launch_and_resume_is_interactive_with_deny(tmp_path: Path) -> None:
    launched = agents.launch_argv("grok", "ask", None, None, "sid-1", cwd=tmp_path, read_only=True)
    resumed = agents.resume_argv("grok", "sid-1", "follow up", None, None, str(tmp_path), read_only=True)
    for argv in (launched, resumed):
        assert "-p" not in argv
        assert "--single" not in argv
        assert "--deny" in argv
        deny_values = [argv[i + 1] for i, tok in enumerate(argv) if tok == "--deny"]
        assert any("Edit(" in rule for rule in deny_values)
        assert any("git push" in rule for rule in deny_values)


# --- 3. Supervisor launcher passes read_only for director ----------------------------------------


def test_launcher_passes_read_only_for_director(tmp_path: Path) -> None:
    from swfactory.supervisor import launcher

    root = tmp_path / ".factory" / "state"
    root.mkdir(parents=True)
    spec = runs.RunSpec({"kind": "director", "id": "repo"}, "director", "codex", "hello", str(tmp_path), "Director")
    run = runs.create_run(root, spec)
    captured: list[list[str]] = []

    def fake_run(self: launcher.Supervisor, first_argv: Any, initial_run: runs.Run) -> int:
        captured.append(first_argv())
        return 0

    with patch.object(launcher.Supervisor, "run", fake_run):
        rc = launcher.run_agent(root, run["id"], lambda *_a: False)

    assert rc == 0
    assert captured and "-s" in captured[0] and captured[0][captured[0].index("-s") + 1] == "read-only"


# --- 4. app/agents/director.py and board/actions/director.py -------------------------------------


def test_director_start_uses_lead_or_director_override_and_is_singleton(tmp_path: Path) -> None:
    from swfactory.app.agents import director

    ctx = _make_ctx(
        tmp_path,
        '[agents]\nlead = "claude"\ndirector = "codex"\n[models.codex]\nlead = "gpt-5"\nlead_effort = "medium"\n',
    )
    opened: list[tuple[str, Path, list[str], str]] = []

    class FakeOpener(terminals.TerminalOpener):
        name = "fake"

        def open(self, title: str, cwd: Path, argv: list[str], run_id: str) -> str:
            opened.append((title, cwd, argv, run_id))
            return "term-1"

    with patch("swfactory.app.task_context.opener", return_value=FakeOpener()):
        first, warnings = director.start(ctx, question="What is stuck?")

    assert warnings == []
    assert first["agent"] == "codex"
    assert first["model"] == "gpt-5"
    assert first["existing"] is False
    assert len(opened) == 1
    assert opened[0][1] == ctx.main_checkout

    run = runs.read(ctx.store.root, first["run"])
    assert run is not None
    assert run["role"] == "director"
    assert run["subject"] == {"kind": "director", "id": "repo"}
    assert run["mcp"] == "none"

    # Calling start again while the run is alive returns the existing run without opening a second terminal.
    with patch("swfactory.app.task_context.opener", side_effect=AssertionError("should not probe opener")):
        second, _ = director.start(ctx)
    assert second["run"] == first["run"]
    assert second["existing"] is True
    assert len(opened) == 1


def test_director_start_falls_back_to_lead_and_refuses_when_missing(tmp_path: Path) -> None:
    from swfactory.app.agents import director

    ctx_missing = _make_ctx(tmp_path / "empty", "")
    with pytest.raises(FactoryError) as exc:
        director.start(ctx_missing)
    assert exc.value.code == "agent_missing"

    ctx_lead = _make_ctx(tmp_path / "lead", '[agents]\nlead = "grok"\n')

    class FakeOpener(terminals.TerminalOpener):
        name = "fake"

        def open(self, title: str, cwd: Path, argv: list[str], run_id: str) -> str:
            return "term-2"

    with patch("swfactory.app.task_context.opener", return_value=FakeOpener()):
        result, _ = director.start(ctx_lead)
    assert result["agent"] == "grok"
    assert result["existing"] is False


def test_director_start_rejects_invalid_question_and_starts_new_after_finished(tmp_path: Path) -> None:
    from swfactory.app.agents import director

    ctx = _make_ctx(tmp_path)
    with pytest.raises(FactoryError) as exc:
        director.start(ctx, question="   ")
    assert exc.value.code == "usage_error"

    class FakeOpener(terminals.TerminalOpener):
        name = "fake"

        def open(self, title: str, cwd: Path, argv: list[str], run_id: str) -> str:
            return "term-3"

    with patch("swfactory.app.task_context.opener", return_value=FakeOpener()):
        first, _ = director.start(ctx)
        runs.update(ctx.store.root, first["run"], lambda r: r.update(status="finished", ended_at=runs.now()))
        second, _ = director.start(ctx)

    assert second["run"] != first["run"]
    assert second["existing"] is False


def test_director_board_action_spec_and_unregistered(tmp_path: Path) -> None:
    from swfactory.board.actions import director as director_action
    from swfactory.board.actions import registry

    assert director_action.DIRECTOR_START.route not in registry.ACTIONS

    ctx = _make_ctx(tmp_path)

    class FakeOpener(terminals.TerminalOpener):
        name = "fake"

        def open(self, title: str, cwd: Path, argv: list[str], run_id: str) -> str:
            return f"{sys.executable}:term-4"

    params = Params(director_action.DIRECTOR_START.fields, {"text": "What next?"})
    with patch("swfactory.app.task_context.opener", return_value=FakeOpener()):
        data, warnings = director_action.DIRECTOR_START.handler(params, ctx)
    assert warnings == []
    assert data["agent"] == "codex"
    assert data["existing"] is False
