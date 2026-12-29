import json
from datetime import UTC, datetime, timedelta

import pytest

from swfactory.cli.dispatch import main
from swfactory.core import clock as core_clock
from swfactory.core.output import FactoryError
from swfactory.store import locks


class Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> str:
        return self.at.strftime("%Y-%m-%dT%H:%M:%SZ")

    def advance(self, seconds: int) -> None:
        self.at += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(core_clock, "now", fake)
    return fake


def test_acquire_when_free_writes_the_lock(tmp_path, clock):
    assert locks.acquire(tmp_path, "dev-stack", "CHG-1.1", ttl_seconds=60)
    stored = json.loads((tmp_path / "locks" / "dev-stack.json").read_text())
    assert stored == {"holder_task_id": "CHG-1.1", "acquired_at": "2026-01-01T00:00:00Z",
                      "heartbeat_at": "2026-01-01T00:00:00Z", "ttl_seconds": 60}


def test_second_task_cannot_take_a_fresh_lock(tmp_path, clock):
    assert locks.acquire(tmp_path, "dev-stack", "CHG-1.1", ttl_seconds=60)
    clock.advance(60)
    assert not locks.acquire(tmp_path, "dev-stack", "CHG-2.1")
    assert locks.status(tmp_path, "dev-stack")["holder_task_id"] == "CHG-1.1"


def test_second_task_takes_a_stale_lock(tmp_path, clock):
    locks.acquire(tmp_path, "dev-stack", "CHG-1.1", ttl_seconds=60)
    clock.advance(61)
    assert locks.status(tmp_path, "dev-stack")["stale"] is True
    assert locks.acquire(tmp_path, "dev-stack", "CHG-2.1")
    lock = locks.status(tmp_path, "dev-stack")
    assert lock["holder_task_id"] == "CHG-2.1"
    assert lock["acquired_at"] == "2026-01-01T00:01:01Z"
    assert lock["stale"] is False


def test_holder_reacquiring_refreshes_and_keeps_acquired_at(tmp_path, clock):
    locks.acquire(tmp_path, "dev-stack", "CHG-1.1", ttl_seconds=60)
    clock.advance(30)
    assert locks.acquire(tmp_path, "dev-stack", "CHG-1.1", ttl_seconds=60)
    lock = locks.status(tmp_path, "dev-stack")
    assert (lock["acquired_at"], lock["heartbeat_at"]) == ("2026-01-01T00:00:00Z", "2026-01-01T00:00:30Z")


def test_release_by_a_non_holder_is_a_no_op(tmp_path, clock):
    assert locks.release(tmp_path, "dev-stack", "CHG-1.1") is False  # missing lock: no error
    locks.acquire(tmp_path, "dev-stack", "CHG-1.1")
    assert locks.release(tmp_path, "dev-stack", "CHG-2.1") is False
    assert locks.status(tmp_path, "dev-stack")["holder_task_id"] == "CHG-1.1"
    assert locks.release(tmp_path, "dev-stack", "CHG-1.1") is True
    assert locks.status(tmp_path, "dev-stack") is None
    assert locks.acquire(tmp_path, "dev-stack", "CHG-2.1")


def test_heartbeat_extends_freshness(tmp_path, clock):
    locks.acquire(tmp_path, "dev-stack", "CHG-1.1", ttl_seconds=60)
    clock.advance(50)
    assert locks.heartbeat(tmp_path, "dev-stack", "CHG-1.1")
    clock.advance(50)  # 100 s after acquiring, 50 s after the heartbeat
    assert locks.status(tmp_path, "dev-stack")["stale"] is False
    assert not locks.acquire(tmp_path, "dev-stack", "CHG-2.1")


def test_heartbeat_by_a_non_holder_is_a_no_op(tmp_path, clock):
    assert locks.heartbeat(tmp_path, "dev-stack", "CHG-1.1") is False
    locks.acquire(tmp_path, "dev-stack", "CHG-1.1", ttl_seconds=60)
    clock.advance(30)
    assert locks.heartbeat(tmp_path, "dev-stack", "CHG-2.1") is False
    assert locks.status(tmp_path, "dev-stack")["heartbeat_at"] == "2026-01-01T00:00:00Z"


def test_status_reports_holder_or_none(tmp_path, clock):
    assert locks.status(tmp_path, "dev-stack") is None
    locks.acquire(tmp_path, "dev-stack", "CHG-1.1")
    assert locks.status(tmp_path, "dev-stack") == {
        "environment": "dev-stack", "holder_task_id": "CHG-1.1", "acquired_at": "2026-01-01T00:00:00Z",
        "heartbeat_at": "2026-01-01T00:00:00Z", "ttl_seconds": 900, "stale": False}


def test_environments_are_independent(tmp_path, clock):
    assert locks.acquire(tmp_path, "dev-stack", "CHG-1.1")
    assert locks.acquire(tmp_path, "staging", "CHG-2.1")


def test_corrupted_lock_counts_as_free(tmp_path, clock):
    (tmp_path / "locks").mkdir()
    (tmp_path / "locks" / "dev-stack.json").write_text("{not json")
    assert locks.status(tmp_path, "dev-stack") is None
    assert locks.acquire(tmp_path, "dev-stack", "CHG-1.1")


@pytest.mark.parametrize("name", ["../escape", ".hidden", "a/b", ""])
def test_unsafe_environment_names_are_refused(tmp_path, name):
    with pytest.raises(FactoryError) as exc:
        locks.acquire(tmp_path, name, "CHG-1.1")
    assert exc.value.code == "invalid_environment"


# CLI


def run(capsys, argv):
    code = main([*argv, "--json", *([] if argv[:2] == ("task", "review") else ["--full"])])
    return code, json.loads(capsys.readouterr().out)


def test_cli_lock_unlock_status(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo.root)
    code, out = run(capsys, ["env", "status", "dev-stack"])
    assert code == 0
    assert out["data"] == {"environment": "dev-stack", "lock": None}

    code, out = run(capsys, ["env", "lock", "dev-stack", "--task", "1.1", "--ttl", "120"])
    assert code == 0
    assert out["data"]["acquired"] is True
    assert out["data"]["lock"]["holder_task_id"] == "CHG-1.1"
    assert out["data"]["lock"]["ttl_seconds"] == 120
    assert (repo.root / ".factory" / "state" / "locks" / "dev-stack.json").exists()

    code, out = run(capsys, ["env", "lock", "dev-stack", "--task", "CHG-2.1"])
    assert code == 4
    assert out["error"]["code"] == "environment_locked"
    assert "swfactory env status" in out["error"]["next"]
    assert "CHG-1.1" in out["error"]["message"]

    code, out = run(capsys, ["env", "heartbeat", "dev-stack", "--task", "CHG-1.1"])
    assert code == 0
    assert out["data"]["lock"]["holder_task_id"] == "CHG-1.1"

    code, out = run(capsys, ["env", "heartbeat", "dev-stack", "--task", "CHG-2.1"])
    assert code == 4
    assert out["error"]["code"] == "not_lock_holder"

    code, out = run(capsys, ["env", "unlock", "dev-stack", "--task", "CHG-2.1"])
    assert code == 0
    assert out["data"]["released"] is False
    assert out["warnings"]

    code, out = run(capsys, ["env", "status", "dev-stack"])
    assert out["data"]["lock"]["holder_task_id"] == "CHG-1.1"

    code, out = run(capsys, ["env", "unlock", "dev-stack", "--task", "CHG-1.1"])
    assert code == 0
    assert out["data"] == {"environment": "dev-stack", "released": True}

    code, out = run(capsys, ["env", "status", "dev-stack"])
    assert out["data"]["lock"] is None


def test_cli_lock_rejects_non_positive_ttl(capsys):
    code, out = run(capsys, ["env", "lock", "dev-stack", "--task", "CHG-1.1", "--ttl", "0"])
    assert code == 2
    assert out["error"]["code"] == "usage_error"


@pytest.mark.parametrize("action", ["lock", "unlock", "heartbeat", "status"])
def test_env_commands_have_help(action):
    with pytest.raises(SystemExit) as exc:
        main(["env", action, "--help"])
    assert exc.value.code == 0


@pytest.mark.parametrize("lock", [{"holder_task_id": "CHG-1.1", "ttl_seconds": 900},
                                  {"holder_task_id": "CHG-1.1", "heartbeat_at": "2026-01-01T00:00:00Z"}])
def test_a_lock_missing_its_heartbeat_or_ttl_is_stale_and_can_be_taken(tmp_path, clock, lock):
    (tmp_path / "locks").mkdir()
    (tmp_path / "locks" / "dev-stack.json").write_text(json.dumps(lock))
    assert locks.status(tmp_path, "dev-stack")["stale"] is True
    assert locks.acquire(tmp_path, "dev-stack", "CHG-2.1")
    assert locks.status(tmp_path, "dev-stack")["holder_task_id"] == "CHG-2.1"


def test_an_unreadable_lock_file_counts_as_no_lock(tmp_path):
    (tmp_path / "locks").mkdir()
    (tmp_path / "locks" / "dev-stack.json").write_bytes(b"\xff\xfe not utf-8")
    (tmp_path / "locks" / "landing.holder").mkdir()  # reading a folder is an OSError
    assert locks.status(tmp_path, "dev-stack") is None
    assert locks.landing_holder(tmp_path) is None
