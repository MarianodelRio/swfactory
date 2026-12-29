"""Tests for environment lock application operations (`swfactory.app.env`)."""

from __future__ import annotations

import pytest

from swfactory.app import env
from swfactory.core.output import EXIT_CONFLICT, FactoryError


def test_env_lock_status_heartbeat_and_unlock(tmp_path):
    locked, warnings = env.lock(tmp_path, "staging", "CHG-1.1", 900)
    assert warnings == []
    assert locked["environment"] == "staging"
    assert locked["acquired"] is True
    assert locked["lock"]["holder_task_id"] == "CHG-1.1"

    status, warnings = env.status(tmp_path, "staging")
    assert warnings == []
    assert status["lock"]["holder_task_id"] == "CHG-1.1"

    beat, warnings = env.heartbeat(tmp_path, "staging", "CHG-1.1")
    assert warnings == []
    assert beat["lock"]["holder_task_id"] == "CHG-1.1"

    released, warnings = env.unlock(tmp_path, "staging", "CHG-1.1")
    assert warnings == []
    assert released == {"environment": "staging", "released": True}

    after, warnings = env.status(tmp_path, "staging")
    assert warnings == []
    assert after == {"environment": "staging", "lock": None}


def test_env_lock_conflict_and_unlock_warning(tmp_path):
    env.lock(tmp_path, "staging", "CHG-1.1", 60)

    with pytest.raises(FactoryError) as exc:
        env.lock(tmp_path, "staging", "CHG-1.2", 60)
    assert exc.value.code == "environment_locked"
    assert exc.value.exit_code == EXIT_CONFLICT

    with pytest.raises(FactoryError) as exc_hb:
        env.heartbeat(tmp_path, "staging", "CHG-1.2")
    assert exc_hb.value.code == "not_lock_holder"
    assert exc_hb.value.exit_code == EXIT_CONFLICT

    released, warnings = env.unlock(tmp_path, "staging", "CHG-1.2")
    assert released == {"environment": "staging", "released": False}
    assert warnings == ["CHG-1.2 does not hold staging; nothing released"]
