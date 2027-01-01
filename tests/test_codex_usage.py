"""Tests for Codex local quota reading from rollout JSONL files."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import set_home

from swfactory.adapters.agents import get
from swfactory.app import task_context
from swfactory.app.pilot import facts as pilot_facts
from swfactory.board import collect as board_collect
from swfactory.core import system
from swfactory.core.clock import iso
from swfactory.domain import pilot as domain_pilot
from swfactory.store.state import TaskStore


def _write_rollout(root: Path, rel: str, lines: list[dict[str, Any] | str], *, mtime: float | None = None) -> Path:
    path = root / "sessions" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(line if isinstance(line, str) else json.dumps(line) for line in lines) + "\n"
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _token_event(
    *,
    timestamp: str,
    primary: dict[str, Any] | None = None,
    secondary: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rate_limits: dict[str, Any] = {"limit_id": "codex"}
    if primary is not None:
        rate_limits["primary"] = primary
    if secondary is not None:
        rate_limits["secondary"] = secondary
    if extra:
        rate_limits.update(extra)
    return {
        "timestamp": timestamp,
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"total_token_usage": {"input_tokens": 100, "output_tokens": 20}},
            "rate_limits": rate_limits,
        },
    }


def test_codex_local_usage_both_windows(tmp_path: Path) -> None:
    codex = get("codex")
    home = tmp_path / "home"
    now_dt = datetime.now(UTC).replace(microsecond=0)
    p_reset = int((now_dt + timedelta(hours=3)).timestamp())
    s_reset = int((now_dt + timedelta(days=4)).timestamp())
    _write_rollout(
        home / ".codex",
        "2026/12/30/rollout-1.jsonl",
        [
            {
                "timestamp": iso(now_dt.timestamp()),
                "type": "session_meta",
                "payload": {"id": "s1", "cwd": str(tmp_path)},
            },
            _token_event(
                timestamp=iso(now_dt.timestamp()),
                primary={"used_percent": 32.5, "window_minutes": 300, "resets_at": p_reset},
                secondary={"used_percent": 75.0, "window_minutes": 10080, "resets_at": s_reset},
                extra={"account_id": "secret-acc-123", "plan_type": "pro"},
            ),
        ],
    )

    got = codex.local_usage(home, {})
    assert got == {
        "session": {"used_percent": 32.5, "resets_at": iso(p_reset)},
        "weekly": {"used_percent": 75, "resets_at": iso(s_reset)},
    }
    assert "secret-acc-123" not in json.dumps(got)


def test_codex_local_usage_only_primary(tmp_path: Path) -> None:
    codex = get("codex")
    home = tmp_path / "home"
    now_dt = datetime.now(UTC).replace(microsecond=0)
    p_reset = int((now_dt + timedelta(hours=2)).timestamp())
    _write_rollout(
        home / ".codex",
        "2026/12/30/rollout-1.jsonl",
        [
            _token_event(
                timestamp=iso(now_dt.timestamp()),
                primary={"used_percent": 40, "window_minutes": 300, "resets_at": p_reset},
            ),
        ],
    )

    assert codex.local_usage(home, {}) == {
        "session": {"used_percent": 40, "resets_at": iso(p_reset)},
        "weekly": None,
    }


def test_codex_local_usage_resets_in_seconds_form(tmp_path: Path) -> None:
    codex = get("codex")
    home = tmp_path / "home"
    now_dt = datetime.now(UTC).replace(microsecond=0)
    event_ts = now_dt - timedelta(minutes=10)
    expected_p = int((event_ts + timedelta(seconds=3600)).timestamp())
    expected_s = int((event_ts + timedelta(seconds=86400)).timestamp())
    _write_rollout(
        home / ".codex",
        "2026/12/30/rollout-1.jsonl",
        [
            _token_event(
                timestamp=iso(event_ts.timestamp()),
                primary={"used_percent": 18, "window_minutes": 300, "resets_in_seconds": 3600},
                secondary={"used_percent": 55, "window_minutes": 10080, "resets_in_seconds": 86400},
            ),
        ],
    )

    assert codex.local_usage(home, {}) == {
        "session": {"used_percent": 18, "resets_at": iso(expected_p)},
        "weekly": {"used_percent": 55, "resets_at": iso(expected_s)},
    }


def test_codex_local_usage_drops_stale_window(tmp_path: Path) -> None:
    codex = get("codex")
    home = tmp_path / "home"
    now_dt = datetime.now(UTC).replace(microsecond=0)
    past_reset = int((now_dt - timedelta(minutes=5)).timestamp())
    future_reset = int((now_dt + timedelta(days=2)).timestamp())
    _write_rollout(
        home / ".codex",
        "2026/12/30/rollout-1.jsonl",
        [
            _token_event(
                timestamp=iso((now_dt - timedelta(hours=1)).timestamp()),
                primary={"used_percent": 99, "window_minutes": 300, "resets_at": past_reset},
                secondary={"used_percent": 42, "window_minutes": 10080, "resets_at": future_reset},
            ),
        ],
    )

    assert codex.local_usage(home, {}) == {
        "session": None,
        "weekly": {"used_percent": 42, "resets_at": iso(future_reset)},
    }

    # When both windows are past reset, nothing is returned.
    _write_rollout(
        home / ".codex",
        "2026/12/30/rollout-2.jsonl",
        [
            _token_event(
                timestamp=iso((now_dt - timedelta(hours=1)).timestamp()),
                primary={"used_percent": 99, "window_minutes": 300, "resets_at": past_reset},
                secondary={"used_percent": 88, "window_minutes": 10080, "resets_at": past_reset},
            ),
        ],
        mtime=time.time() + 10,
    )
    system._listings.clear()  # Windows may keep the day folder's mtime, so its cached listing would hide the file
    assert codex.local_usage(home, {}) is None


def test_codex_local_usage_skips_malformed_and_uses_newest_event(tmp_path: Path) -> None:
    codex = get("codex")
    home = tmp_path / "home"
    now_dt = datetime.now(UTC).replace(microsecond=0)
    old_reset = int((now_dt + timedelta(hours=1)).timestamp())
    new_reset = int((now_dt + timedelta(hours=4)).timestamp())
    _write_rollout(
        home / ".codex",
        "2026/12/30/rollout-1.jsonl",
        [
            "{not valid json",
            _token_event(
                timestamp=iso((now_dt - timedelta(minutes=20)).timestamp()),
                primary={"used_percent": 10, "window_minutes": 300, "resets_at": old_reset},
            ),
            "null",
            '{"type": "event_msg", "payload": {"type": "token_count", "rate_limits": null}}',
            _token_event(
                timestamp=iso(now_dt.timestamp()),
                primary={"used_percent": 65, "window_minutes": 300, "resets_at": new_reset},
            ),
            "{truncated tail line",
        ],
    )

    assert codex.local_usage(home, {}) == {
        "session": {"used_percent": 65, "resets_at": iso(new_reset)},
        "weekly": None,
    }


def test_codex_local_usage_reads_codex_home_and_account_homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    codex = get("codex")
    home = tmp_path / "home"
    codex_home = tmp_path / "custom-codex"
    account_home = tmp_path / "acc-codex"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    now_dt = datetime.now(UTC).replace(microsecond=0)
    r1 = int((now_dt + timedelta(hours=2)).timestamp())
    r2 = int((now_dt + timedelta(hours=3)).timestamp())

    _write_rollout(
        codex_home,
        "2026/12/30/rollout-1.jsonl",
        [_token_event(timestamp=iso(now_dt.timestamp()), primary={"used_percent": 22, "resets_at": r1})],
        mtime=1000.0,
    )
    assert codex.local_usage(home, {}) == {
        "session": {"used_percent": 22, "resets_at": iso(r1)},
        "weekly": None,
    }

    _write_rollout(
        account_home,
        "2026/12/30/rollout-2.jsonl",
        [_token_event(timestamp=iso(now_dt.timestamp()), primary={"used_percent": 77, "resets_at": r2})],
        mtime=2000.0,
    )
    assert codex.local_usage(home, {"codex": {"accounts": [{"home": str(account_home)}]}}) == {
        "session": {"used_percent": 77, "resets_at": iso(r2)},
        "weekly": None,
    }


def test_codex_board_usage_and_pilot_threshold(
    project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_orca
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    set_home(monkeypatch, home)
    ctx = task_context.Context(project.root, TaskStore(project.root / ".factory" / "state"))

    # No rollout files -> not_available
    empty_data = board_collect.collect(ctx, home)
    by_provider = {u["provider"]: u for u in empty_data["usage"]}
    assert by_provider["codex"] == {
        "provider": "codex",
        "session": None,
        "weekly": None,
        "source": None,
        "as_of": None,
        "usage_status": "not_available",
    }

    # With rollout file -> board usage entry and Pilot threshold read it
    now_dt = datetime.now(UTC).replace(microsecond=0)
    p_reset = int((now_dt + timedelta(hours=3)).timestamp())
    s_reset = int((now_dt + timedelta(days=5)).timestamp())
    _write_rollout(
        home / ".codex",
        "2026/12/30/rollout-1.jsonl",
        [
            _token_event(
                timestamp=iso(now_dt.timestamp()),
                primary={"used_percent": 92, "window_minutes": 300, "resets_at": p_reset},
                secondary={"used_percent": 40, "window_minutes": 10080, "resets_at": s_reset},
            ),
        ],
    )
    data = board_collect.collect(ctx, home)
    by_provider = {u["provider"]: u for u in data["usage"]}
    codex_entry = by_provider["codex"]
    assert codex_entry["usage_status"] == "ok"
    assert codex_entry["source"] == "sessions"
    assert codex_entry["as_of"]
    assert codex_entry["session"] == {"used_percent": 92, "resets_at": iso(p_reset)}
    assert codex_entry["weekly"] == {"used_percent": 40, "resets_at": iso(s_reset)}

    # Pilot threshold uses the same numbers as the board
    snap_facts = pilot_facts.facts_from_snapshot(
        data,
        ctx,
        {"mode": "autopilot", "max_running": 2, "quota_threshold": 90},
        at=iso(now_dt.timestamp()),
    )
    assert snap_facts.usage["codex"].used_percent == 92.0
    assert snap_facts.usage["codex"].resets_at == iso(p_reset)
    task_fact = domain_pilot.TaskPilotFact(
        id="CHG-1.1",
        state="ready",
        why_code="ready_to_start",
        in_todo=True,
        lead_provider="codex",
        todo_index=0,
    )
    decision = domain_pilot.decide(
        domain_pilot.PilotFacts(
            tasks=(task_fact,),
            quota_threshold=90,
            usage=snap_facts.usage,
        ),
        {"mode": "autopilot", "paused": False, "max_running": 2, "quota_threshold": 90},
        iso(now_dt.timestamp()),
    )
    assert decision["action"] == "none"
    assert decision["next"]["code"] == "quota"

    # Orca data wins over local rollout files
    orca_reset = int((now_dt + timedelta(hours=1)).timestamp() * 1000)
    fake_orca.respond("account list", {"id": "x", "ok": True, "result": {
        "claude": {"accounts": [], "activeAccountId": None},
        "codex": {"accounts": [], "activeAccountId": None},
        "rateLimits": {
            "codex": {
                "provider": "codex",
                "status": "ok",
                "error": None,
                "session": {"usedPercent": 15, "windowMinutes": 300, "resetsAt": orca_reset},
                "weekly": None,
            },
        },
    }})
    orca_ctx = task_context.Context(project.root, TaskStore(project.root / ".factory" / "state"))
    orca_data = board_collect.collect(orca_ctx, home)
    orca_codex = {u["provider"]: u for u in orca_data["usage"]}["codex"]
    assert orca_codex["source"] == "orca"
    assert orca_codex["usage_status"] == "ok"
    assert orca_codex["session"] == {"used_percent": 15, "resets_at": iso(orca_reset / 1000)}
