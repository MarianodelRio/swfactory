"""The shared verify lock is first come, first served, and who holds or waits for it is visible."""

import json
import subprocess
import sys
import threading
import time

import pytest
from conftest import TASK, cli
from test_verify import claimed, configure, store  # noqa: F401 - fixtures

from swfactory import board, locks, tasks
from swfactory.state import TaskStore, iso

A, B, C = "CHG-0012-02", "CHG-0012-03", "CHG-0012-04"


def until(condition):
    end = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def waiting(root):
    return [w["task"] for w in locks.verify_queue(root)["waiting"]]


class Waiter:
    """A thread that asks for the shared lock and keeps it until `done` is set."""

    def __init__(self, root, task, order):
        self.done, self.error = threading.Event(), None

        def run():
            try:
                with locks.shared_verify(root, task):
                    order.append(task)
                    self.done.wait(30)
            except BaseException as exc:  # reported by the test's thread
                self.error = exc

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def finish(self):
        self.done.set()
        self.thread.join(30)
        assert not self.thread.is_alive() and self.error is None, self.error


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(locks, "VERIFY_POLL_SECONDS", 0.01)


def test_waiters_take_the_lock_in_the_order_they_asked(tmp_path, capsys):
    order = []
    holder = Waiter(tmp_path, TASK, order)
    until(lambda: order == [TASK])
    waiters = []
    for count, task in enumerate((A, B, C), start=1):
        waiters.append(Waiter(tmp_path, task, order))
        until(lambda count=count: len(waiting(tmp_path)) == count)
    assert waiting(tmp_path) == [A, B, C]
    places = locks.verify_places(tmp_path)
    assert places[TASK]["state"] == "running" and places[TASK]["since"]
    assert [(places[t]["position"], places[t]["behind"]) for t in (A, B, C)] == [(1, TASK), (2, A), (3, B)]
    for done, following in zip((holder, *waiters), (A, B, C), strict=False):
        done.finish()
        until(lambda following=following: order[-1] == following)
    waiters[-1].finish()
    assert order == [TASK, A, B, C]
    assert locks.verify_queue(tmp_path) == {"holder": None, "waiting": []}
    assert not list((tmp_path / "locks" / "verify-queue").iterdir())
    assert "position 3 in the queue" in capsys.readouterr().err


def test_a_later_one_does_not_take_a_free_lock_before_an_older_waiter(tmp_path, monkeypatch, capsys):
    with locks._place(tmp_path, A):  # A waits and has not polled since the lock became free
        monkeypatch.setattr(locks, "VERIFY_WAIT_SECONDS", 0.1)
        with pytest.raises(locks.FactoryError) as caught, locks.shared_verify(tmp_path, B):
            pytest.fail("overtook")
    assert caught.value.code == "verify_busy" and A in caught.value.message
    assert f"waiting for the verify of {A}" in capsys.readouterr().err
    assert waiting(tmp_path) == []  # the one that gave up left the queue


@pytest.mark.parametrize("has_lock_file", [True, False])
def test_the_ticket_of_a_dead_waiter_is_skipped_and_removed(tmp_path, has_lock_file):
    queue = tmp_path / "locks" / "verify-queue"
    queue.mkdir(parents=True)
    (queue / "dead.json").write_text(json.dumps({"number": 1, "task": A, "pid": 999999, "asked_at": "x"}))
    if has_lock_file:
        (queue / "dead.lock").touch()
    assert waiting(tmp_path) == []
    with locks.shared_verify(tmp_path, B):
        pass
    assert not list(queue.iterdir())


def test_a_killed_waiter_does_not_block_the_next(tmp_path):
    script = ("import sys, pathlib\nfrom swfactory import locks\n"
              f"with locks.shared_verify(pathlib.Path(sys.argv[1]), {B!r}):\n    pass\n")
    order = []
    holder = Waiter(tmp_path, TASK, order)
    until(lambda: order == [TASK])
    process = subprocess.Popen([sys.executable, "-c", script, str(tmp_path)], stderr=subprocess.DEVNULL)
    try:
        until(lambda: waiting(tmp_path) == [B])
    finally:
        process.kill()
        process.wait()
    after = Waiter(tmp_path, C, order)
    until(lambda: C in waiting(tmp_path))
    holder.finish()
    until(lambda: order == [TASK, C])
    after.finish()


def test_a_leftover_holder_file_is_not_a_holder(tmp_path):
    (tmp_path / "locks").mkdir()
    (tmp_path / "locks" / "verify.lock").touch()
    (tmp_path / "locks" / "verify.holder").write_text(json.dumps({"task": A, "pid": 1, "started_at": "x"}))
    assert locks.verify_queue(tmp_path) == {"holder": None, "waiting": []}


def test_the_queue_shows_in_task_show_and_status(claimed, capsys):  # noqa: F811
    root = claimed.root / ".factory" / "state"
    assert "verify_lock" not in cli(capsys, "task", "show", TASK)[1]["data"]
    with locks.shared_verify(root, A), locks._place(root, TASK):
        for full in ((), ("--full",)):
            shown = cli(capsys, "task", "show", TASK, *full)[1]["data"]["verify_lock"]
            assert (shown["state"], shown["position"], shown["behind"]) == ("queued", 1, A)
            rows = cli(capsys, "status", *full)[1]["data"]["tasks"]
            found = {row["id"]: row.get("verify_lock") for row in rows}
            assert found[TASK] == shown
            assert all(place is None for task, place in found.items() if task not in (TASK, A))


def test_the_board_row_says_who_waits(claimed, tmp_path):  # noqa: F811
    root = claimed.root / ".factory" / "state"
    ctx = tasks.Context(claimed.root, TaskStore(root))

    def row():
        return next(r for r in board.collect(ctx, tmp_path, fetch_antigravity=False)["tasks"] if r["id"] == TASK)

    assert "verify_lock" not in row()
    with locks.shared_verify(root, A), locks._place(root, TASK):
        assert row()["verify_lock"]["behind"] == A
    assert "verify_lock" not in row()  # though the rest of the row is reused


def test_check_waits_for_the_shared_verify_queue_when_exclusive(claimed, store, tmp_path):  # noqa: F811
    marker = tmp_path / "ran"
    (claimed.root / ".factory").mkdir(exist_ok=True)
    (claimed.root / ".factory/config.toml").write_text(
        f'schema_version = 1\n[checks]\ntest = "python -c \\"open(r\'{marker.as_posix()}\', \'w\').close()\\""\n'
        "[verify]\nexclusive = true\n",
        encoding="utf-8",
    )
    order = []
    holder = Waiter(store.root, TASK, order)
    until(lambda: order == [TASK])
    process = subprocess.Popen(
        [sys.executable, "-m", "swfactory", "check", "--json"],
        cwd=claimed.root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        until(lambda: waiting(store.root) == ["swfactory check"])
        assert not marker.exists()
        holder.finish()
        stdout, stderr = process.communicate(timeout=30)
    finally:
        holder.finish()
        if process.poll() is None:
            process.kill()
    assert process.returncode == 0, stderr
    assert json.loads(stdout)["data"]["passed"] is True
    assert marker.exists()

def stamp(seconds_ago):
    return iso(time.time() - seconds_ago)


def test_a_verify_without_the_shared_lock_shows_its_step_and_time_left(tmp_path):
    with locks.task_verify(tmp_path, A):
        assert locks.verify_places(tmp_path) == {}  # the lock alone (update, landing) is not a verify
        locks.verify_step(tmp_path, A)
        assert locks.verify_places(tmp_path)[A]["state"] == "running"
        locks.verify_step(tmp_path, A, "check:test", expected=1200, rest=60)
        holder = tmp_path / "locks" / f"verify-{A}.holder"
        data = json.loads(holder.read_text())
        holder.write_text(json.dumps({**data, "step_started_at": stamp(500)}))
        place = locks.verify_places(tmp_path)[A]
        assert (place["step"], place["elapsed_seconds"], place["expected_seconds"], place["eta_seconds"]) == (
            "test", 480, 1200, 780)
        locks.verify_step(tmp_path, A, "ac:AC-01")
        place = locks.verify_places(tmp_path)[A]
        assert place["step"] == "AC-01" and "expected_seconds" not in place and "eta_seconds" not in place
    assert locks.verify_places(tmp_path) == {}


def test_a_leftover_task_holder_is_not_a_running_verify(tmp_path):
    (tmp_path / "locks").mkdir()
    (tmp_path / "locks" / f"verify-{A}.lock").touch()
    (tmp_path / "locks" / f"verify-{A}.holder").write_text(json.dumps({"task": A, "verify": True}))
    assert locks.verify_places(tmp_path) == {}


def test_a_queued_verify_knows_the_work_ahead(tmp_path):
    with locks.task_verify(tmp_path, A), locks.shared_verify(tmp_path, A):
        locks.verify_step(tmp_path, A, "check:test", expected=600, rest=0)
        with locks._place(tmp_path, B, 300), locks._place(tmp_path, C):
            places = locks.verify_places(tmp_path)
            assert (places[B]["expected_seconds"], places[B]["eta_seconds"]) == (300, 600)
            assert places[C]["eta_seconds"] == 900 and "expected_seconds" not in places[C]
            with locks._place(tmp_path, TASK):
                assert "eta_seconds" not in locks.verify_places(tmp_path)[TASK]  # C's length is unknown


def test_verify_records_the_step_and_what_it_took_before(claimed, store, capsys, monkeypatch):  # noqa: F811
    configure(claimed, {"test": 'python -c "print(1)"'})
    seen = []
    real = tasks.runner.run

    def spy(command, *args, **kwargs):
        seen.append(locks.verify_places(store.root).get(TASK))
        return real(command, *args, **kwargs)

    monkeypatch.setattr(tasks.runner, "run", spy)
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    assert seen[0]["state"] == "running" and seen[0]["step"] == "test" and "expected_seconds" not in seen[0]

    def took(state):
        for run in state["verification_runs"]:
            run["seconds"] = 90.0
        return state

    store.update_task(TASK, took, "x")
    seen.clear()
    assert cli(capsys, "task", "verify", TASK, "--force")[0] == 0
    step = seen[0]
    assert (step["step"], step["expected_seconds"], step["eta_seconds"]) == ("test", 90, 180)  # the AC command follows
    assert "verify_lock" not in cli(capsys, "task", "show", TASK)[1]["data"]
