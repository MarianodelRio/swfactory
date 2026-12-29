"""The shared verify lock is first come, first served, and who holds or waits for it is visible."""

import json
import os
import subprocess
import sys
import threading
import time

import pytest
from conftest import TASK, cli
from test_verify import claimed, configure, store  # noqa: F401 - fixtures

from swfactory.adapters import runner
from swfactory.app import task_context
from swfactory.board import collect
from swfactory.core import system
from swfactory.store import locks
from swfactory.store.config import load_config, verify_slots
from swfactory.store.state import TaskStore, iso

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

    def __init__(self, root, task, order, slots=1):
        self.done, self.error = threading.Event(), None

        def run():
            try:
                with locks.shared_verify(root, task, slots=slots):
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
    waiters, said = [], []

    def printed(text):
        said.append(capsys.readouterr().err)
        return text in "".join(said)

    for count, task in enumerate((A, B, C), start=1):
        waiters.append(Waiter(tmp_path, task, order))
        until(lambda count=count: len(waiting(tmp_path)) == count)
        # it says its place at its first look, after joining: before anyone ahead may leave
        until(lambda count=count: printed(f"position {count} in the queue"))
    assert waiting(tmp_path) == [A, B, C]
    places = locks.verify_places(tmp_path)
    assert places[TASK]["state"] == "running" and places[TASK]["since"]
    assert [(places[t]["position"], places[t]["behind"]) for t in (A, B, C)] == [(1, TASK), (2, A), (3, B)]
    for done, following in zip((holder, *waiters), (A, B, C), strict=False):
        done.finish()
        until(lambda following=following: order[-1] == following)
    waiters[-1].finish()
    assert order == [TASK, A, B, C]
    assert locks.verify_queue(tmp_path) == {"holder": None, "holders": [], "waiting": []}
    assert not list((tmp_path / "locks" / "verify-queue").iterdir())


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


@pytest.mark.integration
def test_a_killed_waiter_does_not_block_the_next(tmp_path):
    script = ("import sys, pathlib\nfrom swfactory.store import locks\n"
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
    assert locks.verify_queue(tmp_path) == {"holder": None, "holders": [], "waiting": []}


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
    ctx = task_context.Context(claimed.root, TaskStore(root))

    def row():
        return next(r for r in collect.collect(ctx, tmp_path, fetch_antigravity=False)["tasks"] if r["id"] == TASK)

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
    real = runner.run

    def spy(command, *args, **kwargs):
        seen.append(locks.verify_places(store.root).get(TASK))
        return real(command, *args, **kwargs)

    monkeypatch.setattr(runner, "run", spy)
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


# --- slots ([verify] max_parallel) ---------------------------------------------------------------

D = "CHG-0012-05"


def holding(root):
    return [h["task"] for h in locks.verify_queue(root)["holders"]]


def test_two_slots_run_two_and_the_rest_wait_in_order(tmp_path, capsys):
    order = []
    first = Waiter(tmp_path, A, order, slots=2)
    until(lambda: order == [A])
    second = Waiter(tmp_path, B, order, slots=2)
    until(lambda: order == [A, B])
    third = Waiter(tmp_path, C, order, slots=2)
    until(lambda: waiting(tmp_path) == [C])
    fourth = Waiter(tmp_path, D, order, slots=2)
    until(lambda: waiting(tmp_path) == [C, D])
    queue = locks.verify_queue(tmp_path)
    assert queue["holder"]["task"] == A and holding(tmp_path) == [A, B]
    places = locks.verify_places(tmp_path)
    assert [places[t]["state"] for t in (A, B)] == ["running", "running"]
    assert [(places[t]["position"], places[t]["behind"]) for t in (C, D)] == [(1, B), (2, C)]
    second.finish()  # the second slot, not the first
    until(lambda: order == [A, B, C])
    assert waiting(tmp_path) == [D] and sorted(holding(tmp_path)) == [A, C]
    first.finish()
    until(lambda: order == [A, B, C, D])
    third.finish()
    fourth.finish()
    assert locks.verify_queue(tmp_path) == {"holder": None, "holders": [], "waiting": []}
    assert f"waiting for the verify of {A}" in capsys.readouterr().err


def test_the_first_slot_is_the_lock_an_older_swfactory_takes(tmp_path):
    with system.try_lock(tmp_path / "locks" / "verify.lock") as held:
        assert held
        order = []
        one = Waiter(tmp_path, A, order, slots=2)
        until(lambda: order == [A])
        two = Waiter(tmp_path, B, order, slots=2)
        until(lambda: waiting(tmp_path) == [B])
        assert (tmp_path / "locks" / "verify-2.lock").exists()
        one.finish()
        until(lambda: order == [A, B])
        two.finish()


@pytest.mark.integration
def test_a_killed_holder_frees_its_slot(tmp_path):
    script = ("import sys, pathlib, time\nfrom swfactory.store import locks\n"
              f"with locks.shared_verify(pathlib.Path(sys.argv[1]), {B!r}, slots=2):\n    time.sleep(60)\n")
    order = []
    holder = Waiter(tmp_path, A, order, slots=2)
    until(lambda: order == [A])
    process = subprocess.Popen([sys.executable, "-c", script, str(tmp_path)], stderr=subprocess.DEVNULL)
    try:
        until(lambda: holding(tmp_path) == [A, B])
        after = Waiter(tmp_path, C, order, slots=2)
        until(lambda: waiting(tmp_path) == [C])
    finally:
        process.kill()
        process.wait()
    until(lambda: order == [A, C])
    assert sorted(holding(tmp_path)) == [A, C]
    holder.finish()
    after.finish()


def test_the_work_ahead_is_divided_by_the_slots(tmp_path):
    with (locks.task_verify(tmp_path, A), locks.shared_verify(tmp_path, A, slots=2),
          locks.task_verify(tmp_path, B), locks.shared_verify(tmp_path, B, slots=2)):
        locks.verify_step(tmp_path, A, "check:test", expected=600, rest=0)
        locks.verify_step(tmp_path, B, "check:test", expected=1200, rest=0)
        with locks._place(tmp_path, C, 600, slots=2), locks._place(tmp_path, D, slots=2):
            places = locks.verify_places(tmp_path)
            assert [places[t]["state"] for t in (A, B)] == ["running", "running"]
            assert places[C]["eta_seconds"] == 900
            assert places[D]["eta_seconds"] == 1200


@pytest.mark.parametrize(("verify", "slots"), [
    ("", None), ("exclusive = true", 1), ("max_parallel = 3", 3), ("exclusive = true\nmax_parallel = 2", 2),
    ("exclusive = false\nmax_parallel = 1", 1)])
def test_the_slots_the_config_means(tmp_path, verify, slots):
    path = tmp_path / "config.toml"
    path.write_text(f"schema_version = 1\n[verify]\n{verify}\n")
    assert verify_slots(load_config(path)) == slots


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "true", '"2"'])
def test_max_parallel_must_be_a_positive_integer(tmp_path, value):
    path = tmp_path / "config.toml"
    path.write_text(f"schema_version = 1\n[verify]\nmax_parallel = {value}\n")
    with pytest.raises(locks.FactoryError, match="verify.max_parallel"):
        load_config(path)


SHOWS_ENV = ('python -c "import os; print(\'jobs=\' + os.environ.get(\'SWFACTORY_JOBS\', \'-\'), '
             '\'xdist=\' + os.environ.get(\'PYTEST_XDIST_AUTO_NUM_WORKERS\', \'-\'))"')


@pytest.mark.parametrize(("verify", "cores", "preset", "shown"), [
    ({}, 8, None, "jobs=- xdist=-"),
    ({"exclusive": True}, 8, None, "jobs=8 xdist=8"),
    ({"max_parallel": 3}, 8, None, "jobs=2 xdist=2"),
    ({"max_parallel": 4}, 2, None, "jobs=1 xdist=1"),
    ({"max_parallel": 2}, 8, "7", "jobs=4 xdist=7")])
def test_checks_are_told_how_many_jobs_to_use(claimed, store, capsys, monkeypatch,  # noqa: F811
                                              verify, cores, preset, shown):
    monkeypatch.delenv("SWFACTORY_JOBS", raising=False)
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    if preset:
        monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", preset)
    monkeypatch.setattr(os, "cpu_count", lambda: cores)
    configure(claimed, {"test": SHOWS_ENV})
    with (claimed.root / ".factory/config.toml").open("a") as config:
        config.write("[verify]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in verify.items()))
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    run = next(r for r in store.read_task(TASK)["verification_runs"] if "test" in r["checks"])
    assert shown in (store.root / run["evidence"]).read_text()
    seen = []
    real = runner.run

    def spy(*args, **kwargs):
        done = real(*args, **kwargs)
        seen.append(done.output.strip())
        return done

    monkeypatch.setattr(runner, "run", spy)
    assert cli(capsys, "check")[0] == 0
    assert seen == [shown]


def _write_exclusive_config(repo, checks):
    lines = ["schema_version = 1", "[checks]"]
    for name, table in checks.items():
        fields = ", ".join(f"{k} = {json.dumps(v)}" for k, v in table.items())
        lines.append(f"{name} = {{ {fields} }}")
    lines.extend(["[verify]", "exclusive = true"])
    (repo.root / ".factory").mkdir(exist_ok=True)
    (repo.root / ".factory/config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_verify_with_only_light_checks_never_queues(claimed, store, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(locks, "VERIFY_WAIT_SECONDS", 0.1)
    _write_exclusive_config(claimed, {
        "lint": {"command": 'python -c "print(1)"', "slot": False},
        "test": {"command": 'python -c "print(2)"'},
    })
    with locks.shared_verify(store.root, A):
        code, out = cli(capsys, "task", "verify", TASK, "--only", "lint")
    assert code == 0, out
    assert out["data"]["ran"] == ["check:lint"]
    assert store.read_task(TASK)["checks"]["results"]["lint"] == "passed"


def test_verify_runs_light_checks_outside_slot_then_queues_for_slot_checks(claimed, store, capsys, monkeypatch):  # noqa: F811
    _write_exclusive_config(claimed, {
        "lint": {"command": 'python -c "print(1)"', "slot": False},
        "test": {"command": 'python -c "print(2)"'},
    })
    seen = []
    real = runner.run

    def spy(command, *args, **kwargs):
        seen.append((command, locks.verify_queue(store.root)["holder"] is not None))
        return real(command, *args, **kwargs)

    monkeypatch.setattr(runner, "run", spy)
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert out["data"]["status"] == "pass"
    assert seen[0] == ('python -c "print(1)"', False)
    assert seen[1] == ('python -c "print(2)"', True)
    assert len(seen) == 3  # lint (outside), test (inside), AC-01 (inside)


def test_verify_light_check_failure_records_slot_checks_not_run_without_queuing(
        claimed, store, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(locks, "VERIFY_WAIT_SECONDS", 0.1)
    _write_exclusive_config(claimed, {
        "lint": {"command": 'python -c "import sys; sys.exit(1)"', "slot": False},
        "test": {"command": 'python -c "print(2)"'},
    })
    with locks.shared_verify(store.root, A):
        code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert out["data"]["status"] == "fail"
    record = store.read_task(TASK)
    assert record["checks"]["results"] == {"lint": "failed", "test": "not_run"}
    assert record["checks"]["status"] == "not_run"
    assert record["acceptance"]["AC-01"]["status"] == "not_run"


def test_check_light_checks_only_and_failure_never_queue(claimed, store, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(locks, "VERIFY_WAIT_SECONDS", 0.1)
    _write_exclusive_config(claimed, {
        "lint": {"command": 'python -c "print(1)"', "slot": False},
    })
    with locks.shared_verify(store.root, A):
        code, out = cli(capsys, "check")
    assert code == 0, out
    assert out["data"]["passed"] is True
    assert out["data"]["checks"]["lint"]["status"] == "passed"

    _write_exclusive_config(claimed, {
        "lint": {"command": 'python -c "import sys; sys.exit(1)"', "slot": False},
        "test": {"command": 'python -c "print(2)"'},
    })
    with locks.shared_verify(store.root, A):
        code, out = cli(capsys, "check")
    assert code == 0, out
    assert out["data"]["passed"] is False
    assert out["data"]["checks"]["lint"]["status"] == "failed"
    assert out["data"]["checks"]["test"]["status"] == "not_run"


def test_check_runs_light_checks_outside_slot_then_queues_for_slot_checks(claimed, store, capsys, monkeypatch):  # noqa: F811
    _write_exclusive_config(claimed, {
        "lint": {"command": 'python -c "print(1)"', "slot": False},
        "test": {"command": 'python -c "print(2)"'},
    })
    seen = []
    real = runner.run

    def spy(command, *args, **kwargs):
        seen.append((command, locks.verify_queue(store.root)["holder"] is not None))
        return real(command, *args, **kwargs)

    monkeypatch.setattr(runner, "run", spy)
    code, out = cli(capsys, "check")
    assert code == 0, out
    assert out["data"]["passed"] is True
    assert seen == [('python -c "print(1)"', False), ('python -c "print(2)"', True)]
