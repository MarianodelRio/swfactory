"""Tests for the board action registry (`swfactory.board.actions`)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import swfactory
from swfactory.app import (
    design,
    improve_run,
    pilot,
    planning,
    task_approvals,
    task_blocks,
    task_claim,
    task_cleanup,
    task_launch,
    task_publish,
    task_recover,
)
from swfactory.app.task_context import Context
from swfactory.board import server
from swfactory.board.actions import registry, spec
from swfactory.core.output import FactoryError
from swfactory.store.state import TaskStore


def test_every_action_has_examples_and_passes_through_act(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every registered action has at least one example, and posting each example through
    `registry.act` never fails with KeyError (undeclared field) or action_unknown."""
    assert registry.ACTIONS
    ctx = Context(tmp_path, TaskStore(tmp_path / ".factory" / "state"))

    # Stub domain functions that could touch git/subprocess/network if an example happens to pass validation.
    monkeypatch.setattr(design, "approve", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(design, "reject", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(planning, "refuse_if_revising", lambda *_a, **_k: None)
    monkeypatch.setattr(planning, "request_changes", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(planning, "set_group", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(planning, "set_todo", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(planning, "add_idea", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(planning, "edit_idea", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(planning, "drop_idea", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(planning, "design_idea", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_claim, "claim", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_launch, "launch", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_recover, "rework", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_blocks, "unblock_preview", lambda *_a, **_k: {})
    monkeypatch.setattr(task_blocks, "unblock", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_cleanup, "cleanup_preview", lambda *_a, **_k: {})
    monkeypatch.setattr(task_cleanup, "cleanup", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_recover, "recover_preview", lambda *_a, **_k: {})
    monkeypatch.setattr(task_recover, "recover", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_approvals, "approve_category", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_launch, "open_run", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_publish, "publish", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(improve_run, "start", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(pilot, "set_mode", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(pilot, "set_paused", lambda *_a, **_k: ({}, []))

    for route, action in registry.ACTIONS.items():
        assert isinstance(action, spec.Action)
        assert action.route == route
        assert action.examples, f"{route} has no examples"
        for example in action.examples:
            try:
                registry.act(route, dict(example), ctx)
            except FactoryError as exc:
                assert exc.code != "action_unknown", f"{route} returned action_unknown"


def test_params_rejects_undeclared_field() -> None:
    params = spec.Params((spec.text("task"),), {"task": "CHG-1.1", "extra": "val"})
    assert params["task"] == "CHG-1.1"
    with pytest.raises(KeyError):
        _ = params["extra"]


def test_js_only_posts_to_registered_routes_and_board_actions_match() -> None:
    """Every `api/...` route referenced in `templates/board/js/*.js` is either a GET route or in
    the registry, and every registry route is in `board.ACTIONS`."""
    js_dir = Path(swfactory.__file__).parent / "templates" / "board" / "js"
    js_text = "".join(path.read_text(encoding="utf-8") for path in sorted(js_dir.glob("*.js")))
    called = set(re.findall(r'"api/([a-z/-]+)', js_text))
    get_routes = {"board", "design", "tokens", "timeline"}
    registered = {route.removeprefix("/api/") for route in registry.ACTIONS}
    assert called == registered | get_routes
    assert set(registry.ACTIONS) == set(server.ACTIONS)
    assert list(registry.ACTIONS) == list(server.ACTIONS)
