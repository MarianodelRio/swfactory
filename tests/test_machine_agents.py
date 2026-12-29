"""The agents chosen on this computer (⚙ Config, `pilot.json`): saved by the board, used by task launches."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_board import home, live  # noqa: F401

from swfactory.app.review import reviewers
from swfactory.app.task_context import Context
from swfactory.board import collect as board_collect
from swfactory.board import server
from swfactory.core.output import FactoryError
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore

REPO = '[agents]\nlead = "claude"\nreviewer = "claude"\n'


def _ctx(root: Path, config: str = REPO) -> Context:
    path = root / ".factory" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(config, encoding="utf-8")
    return Context(root, TaskStore(root / ".factory" / "state"))


def _choose(ctx: Context, lead: str | None, reviewer: str | None) -> None:
    server.act("/api/config/agents", {"lead": lead, "reviewer": reviewer}, ctx)


def _chosen(ctx: Context, *args: str | None, **kwargs: object) -> tuple[str | None, str | None, str | None]:
    found, _ = reviewers.launch_choices(*args, ctx, **kwargs)  # type: ignore[arg-type, misc]
    return found["agent"], found["reviewer"], found["reviewer_source"]


def test_action_saves_and_clears_in_pilot_json_only(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _choose(ctx, "codex", "antigravity")
    state = store_pilot.read(ctx.store.root)
    assert (state["lead"], state["reviewer"], state["mode"]) == ("codex", "antigravity", "copilot")
    _choose(ctx, "", "")
    state = store_pilot.read(ctx.store.root)
    assert (state["lead"], state["reviewer"]) == (None, None)
    assert (tmp_path / ".factory" / "config.toml").read_text(encoding="utf-8") == REPO


def test_action_refuses_an_unknown_agent(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    with pytest.raises(FactoryError) as exc:
        _choose(ctx, "gpt", None)
    assert exc.value.code == "usage_error"
    assert not store_pilot.state_path(ctx.store.root).exists()


def test_explicit_then_previous_then_machine_then_repository(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    assert _chosen(ctx, None, None) == ("claude", "claude", "config")
    _choose(ctx, "codex", "antigravity")
    assert _chosen(ctx, None, None) == ("codex", "antigravity", "machine")
    previous = {"agent": "claude", "reviewer": "codex"}
    assert _chosen(ctx, "claude", None, previous=previous) == ("claude", "codex", "previous")
    assert _chosen(ctx, "antigravity", "claude", previous=previous)[:2] == ("antigravity", "claude")


def test_no_reviewer_on_this_computer_keeps_the_repository_then_the_lead(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _choose(ctx, "codex", None)
    assert _chosen(ctx, None, None) == ("codex", "claude", "config")
    ctx = _ctx(tmp_path, "")
    assert _chosen(ctx, None, None) == ("codex", "codex", "lead")


def test_design_and_analysis_launches_keep_the_repository_agents(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _choose(ctx, "codex", "antigravity")
    assert _chosen(ctx, None, None, task=False) == ("claude", "claude", "config")


def test_board_payload_carries_both_choices(project, home) -> None:  # noqa: F811
    ctx = Context(project.root, TaskStore(project.root / ".factory" / "state"))
    before = board_collect.collect(ctx, home)["providers"]
    assert before["machine"] == {"lead": None, "reviewer": None}
    _choose(ctx, "codex", "antigravity")
    providers = board_collect.collect(ctx, home)["providers"]
    assert providers["machine"] == {"lead": "codex", "reviewer": "antigravity"}
    assert (providers["agent"], providers["reviewer"]) == (before["agent"], before["reviewer"])
