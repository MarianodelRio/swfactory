import json
import multiprocessing
from pathlib import Path

import pytest

from swfactory.core.output import FactoryError
from swfactory.store.state import TaskStore, empty_state

SPAWN = multiprocessing.get_context("spawn")  # as on macOS and Windows; fork with threads may hang

TASK = "CHG-0001-01"


def _increment(root: str, times: int) -> None:
    store = TaskStore(Path(root))
    for _ in range(times):
        def bump(state):
            state["counter"] = state.get("counter", 0) + 1
            return state

        store.update_task(TASK, bump, "bump")


def _claim(root: str, attempt: int, results) -> None:
    try:
        TaskStore(Path(root)).create_claim(TASK, attempt)
        results.put(("won", attempt))
    except FactoryError as exc:
        results.put((exc.code, attempt))


def test_empty_state_has_the_design_shape():
    state = empty_state(TASK)
    assert state["task"] == TASK
    for key in ("state", "blocked_reason", "blocked_from", "workspace", "attempts", "last_checkpoint",
                "acceptance", "checks", "reviews", "notes", "memory", "commits", "pull_request"):
        assert key in state


def test_read_missing_task_is_none(tmp_path):
    assert TaskStore(tmp_path).read_task(TASK) is None


def test_update_creates_writes_and_logs_an_event(tmp_path):
    store = TaskStore(tmp_path)

    def start(state):
        state["state"] = "in_progress"
        return state

    result = store.update_task(TASK, start, "claim")
    assert result["state"] == "in_progress"
    assert store.read_task(TASK)["state"] == "in_progress"
    assert json.loads((tmp_path / f"{TASK}.json").read_text())["task"] == TASK
    events = [json.loads(line) for line in (tmp_path / f"{TASK}.events.jsonl").read_text().splitlines()]
    assert [e["event"] for e in events] == ["claim"]
    assert events[0]["state"]["state"] == "in_progress"
    assert "at" in events[0]
    assert not list(tmp_path.glob("*.tmp"))


def test_failing_update_changes_nothing(tmp_path):
    store = TaskStore(tmp_path)
    store.update_task(TASK, lambda s: s, "create")

    def boom(state):
        state["state"] = "done"
        raise FactoryError("invalid_transition", "no")

    with pytest.raises(FactoryError):
        store.update_task(TASK, boom, "finish")
    assert store.read_task(TASK)["state"] is None
    assert len((tmp_path / f"{TASK}.events.jsonl").read_text().splitlines()) == 1


@pytest.mark.integration
def test_concurrent_updates_lose_no_write(tmp_path):
    processes = [SPAWN.Process(target=_increment, args=(str(tmp_path), 25)) for _ in range(4)]
    for p in processes:
        p.start()
    for p in processes:
        p.join()
    assert TaskStore(tmp_path).read_task(TASK)["counter"] == 100
    assert len((tmp_path / f"{TASK}.events.jsonl").read_text().splitlines()) == 100


@pytest.mark.integration
def test_concurrent_claims_exactly_one_wins(tmp_path):
    results = SPAWN.Queue()
    processes = [SPAWN.Process(target=_claim, args=(str(tmp_path), n, results)) for n in range(8)]
    for p in processes:
        p.start()
    for p in processes:
        p.join()
    outcomes = [results.get() for _ in processes]
    winners = [a for code, a in outcomes if code == "won"]
    assert len(winners) == 1
    assert sorted(code for code, _ in outcomes if code != "won") == ["task_claimed"] * 7
    assert TaskStore(tmp_path).read_claim(TASK)["attempt"] == winners[0]


def test_release_and_reassign_claim(tmp_path):
    store = TaskStore(tmp_path)
    store.create_claim(TASK, 1)
    store.reassign_claim(TASK, 2)
    assert store.read_claim(TASK)["attempt"] == 2
    store.release_claim(TASK)
    assert store.read_claim(TASK) is None
    store.release_claim(TASK)  # releasing twice is harmless
    store.create_claim(TASK, 3)
    assert store.read_claim(TASK)["attempt"] == 3


def test_reassign_without_claim_fails(tmp_path):
    with pytest.raises(FactoryError) as exc:
        TaskStore(tmp_path).reassign_claim(TASK, 2)
    assert exc.value.code == "not_claimed"


def test_corrupted_json_is_rebuilt_from_events(tmp_path):
    store = TaskStore(tmp_path)

    def step(value):
        def apply(state):
            state["state"] = value
            return state

        return apply

    store.update_task(TASK, step("in_progress"), "claim")
    store.update_task(TASK, step("in_review"), "submit")
    (tmp_path / f"{TASK}.json").write_text("{not json")
    assert store.read_task(TASK)["state"] == "in_review"
    assert json.loads((tmp_path / f"{TASK}.json").read_text())["state"] == "in_review"


def test_corrupted_json_without_events_is_an_error(tmp_path):
    (tmp_path / f"{TASK}.json").write_text("{not json")
    with pytest.raises(FactoryError) as exc:
        TaskStore(tmp_path).read_task(TASK)
    assert exc.value.code == "state_corrupted"


def test_rebuild_skips_a_truncated_last_event(tmp_path):
    store = TaskStore(tmp_path)
    store.update_task(TASK, lambda s: {**s, "state": "in_progress"}, "claim")
    with (tmp_path / f"{TASK}.events.jsonl").open("a") as log:
        log.write('{"event": "submit", "sta')
    assert store.rebuild_from_events(TASK)["state"] == "in_progress"


@pytest.mark.allow_unknown_record_keys
def test_missing_json_with_events_is_rebuilt(tmp_path):
    store = TaskStore(tmp_path)
    store.update_task(TASK, lambda s: {**s, "state": "in_progress"}, "claim")
    (tmp_path / f"{TASK}.json").unlink()
    assert store.read_task(TASK)["state"] == "in_progress"
    (tmp_path / f"{TASK}.json").unlink()
    store.update_task(TASK, lambda s: {**s, "counter": 1}, "touch")
    assert store.read_task(TASK)["state"] == "in_progress"


def test_claim_is_never_seen_empty(tmp_path):
    store = TaskStore(tmp_path)
    store.create_claim(TASK, 1)
    assert store.read_claim(TASK)["attempt"] == 1
    assert not list(tmp_path.glob(".*.tmp"))


def test_released_claim_leaves_no_state(tmp_path):
    store = TaskStore(tmp_path)
    store.create_claim(TASK, 1)
    store.release_claim(TASK)
    assert store.read_task(TASK) is None


def test_corrupted_json_with_an_empty_events_file_is_an_error(tmp_path):
    (tmp_path / f"{TASK}.json").write_text("{not json")
    (tmp_path / f"{TASK}.events.jsonl").write_text("")
    with pytest.raises(FactoryError) as exc:
        TaskStore(tmp_path).read_task(TASK)
    assert exc.value.code == "state_corrupted"


def test_empty_events_file_without_json_is_no_task(tmp_path):
    (tmp_path / f"{TASK}.events.jsonl").write_text("")
    assert TaskStore(tmp_path).read_task(TASK) is None


def test_non_utf8_bytes_in_json_and_events_are_recovered(tmp_path):
    store = TaskStore(tmp_path)
    store.update_task(TASK, lambda s: {**s, "state": "pending"}, "init")
    with (tmp_path / f"{TASK}.events.jsonl").open("ab") as f:
        f.write(b'{"state": "\xff\xfe"}\n')
    (tmp_path / f"{TASK}.json").write_bytes(b"\xff\xfe")
    assert store.read_task(TASK)["state"] == "pending"
    (tmp_path / f"{TASK}.json").write_bytes(b"\xff\xfe")
    updated = store.update_task(TASK, lambda s: {**s, "state": "ready"}, "ready")
    assert updated["state"] == "ready"


@pytest.mark.parametrize(
    "task_id",
    ["../outside", "a/b", "a\\b", "", ".hidden", "..", "CHG-1/../../x", "x/../../../escaped"],
)
def test_a_task_id_that_is_not_a_file_name_is_refused(tmp_path, task_id):
    from swfactory.core.output import EXIT_USAGE, FactoryError
    from swfactory.store.state import TaskStore

    base = tmp_path / "sandbox"
    root = base / "b" / "state"
    root.mkdir(parents=True)
    store = TaskStore(root)
    calls = [
        lambda: store.read_task(task_id),
        lambda: store.update_task(task_id, lambda s: s, "bump"),
        lambda: store.release_claim(task_id),
        lambda: store.reassign_claim(task_id, 1),
    ]
    for call in calls:
        with pytest.raises(FactoryError) as caught:
            call()
        assert caught.value.code == "invalid_task_id" and caught.value.exit_code == EXIT_USAGE
    assert [p for p in base.rglob("*") if p.is_file()] == []
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("raw", [b"", b"{corrupt", b"\xff\xfe"])
def test_corrupted_claim_lock_raises_state_corrupted(tmp_path, raw):
    store = TaskStore(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    lock_file = tmp_path / f"{TASK}.lock"
    lock_file.write_bytes(raw)
    with pytest.raises(FactoryError) as exc:
        store.read_claim(TASK)
    assert exc.value.code == "state_corrupted"
    assert str(lock_file) in exc.value.message
    assert exc.value.next



def test_claims_are_written_masked(tmp_path, monkeypatch):
    from swfactory.core.output import MASK
    from swfactory.store import state as state_module

    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    monkeypatch.setattr(state_module, "now", lambda: secret)
    store = TaskStore(tmp_path)
    store.create_claim(TASK, 1)
    assert secret not in store._claim(TASK).read_text() and MASK in store._claim(TASK).read_text()
    store.reassign_claim(TASK, 2)
    assert secret not in store._claim(TASK).read_text() and MASK in store._claim(TASK).read_text()


def test_task_ids_lists_recorded_tasks_in_sorted_order(tmp_path):
    store = TaskStore(tmp_path / "missing")
    assert store.task_ids() == []
    store = TaskStore(tmp_path)
    store.update_task("CHG-2.1", lambda s: s, "create")
    store.update_task("CHG-1.1", lambda s: s, "create")
    assert store.task_ids() == ["CHG-1.1", "CHG-2.1"]


def test_read_task_waits_while_windows_reports_the_state_file_busy(tmp_path, monkeypatch):
    from swfactory.core import system

    store = TaskStore(tmp_path)
    written = store.update_task(TASK, lambda s: s, "create")
    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setattr(system, "RETRY_SECONDS", 0)
    real = Path.read_text
    busy = [2]

    def read_text(self, *args, **kwargs):
        if self.name == f"{TASK}.json" and busy[0]:
            busy[0] -= 1
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(store, "rebuild_from_events", lambda task_id: pytest.fail("must not rebuild"))
    assert store.read_task(TASK) == written
    assert busy == [0]
