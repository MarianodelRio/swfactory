"""`task verify` locks (per task, and shared with `[verify] exclusive`) and `[verify] ready`."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import TASK, cli
from test_verify import claimed, store  # noqa: F401 - fixtures

from swfactory.adapters import runner
from swfactory.app.task import execution as task_execution
from swfactory.cli.dispatch import main
from swfactory.store import locks

OTHER = "CHG-0012-02"
PASSES = 'python -c "pass"'
FAILS = 'python -c "import sys; print(\'connection refused\'); sys.exit(2)"'


def configure(repo, check=PASSES, **verify):
    lines = ["schema_version = 1", "[checks]", f"test = {json.dumps(check)}", "[verify]"]
    lines += [f"{key} = {json.dumps(value)}" for key, value in verify.items()]
    (repo.root / ".factory").mkdir(exist_ok=True)
    (repo.root / ".factory/config.toml").write_text("\n".join(lines) + "\n")


def marking(path):
    """A command that leaves `path` behind, to tell whether it ran."""
    return f"python -c \"open(r'{path.as_posix()}', 'w').close()\""


def state_dir(repo):
    return repo.root / ".factory" / "state"


# --- per-task lock ------------------------------------------------------------------------------


def start_verify(repo, tmp_path):
    """A real `task verify` in its own process, held inside a check until `release` exists."""
    started, release = tmp_path / "started", tmp_path / "release"
    script = tmp_path / "wait.py"
    script.write_text(
        "import pathlib, time\n"
        f"pathlib.Path({str(started)!r}).touch()\n"
        "end = time.monotonic() + 60\n"
        f"while not pathlib.Path({str(release)!r}).exists() and time.monotonic() < end:\n"
        "    time.sleep(0.05)\n"
    )
    configure(repo, check=f"python {script.as_posix()}")
    process = subprocess.Popen([sys.executable, "-m", "swfactory", "task", "verify", TASK, "--json"],
                               cwd=repo.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    end = time.monotonic() + 30
    while not started.exists():
        assert process.poll() is None, process.communicate()
        assert time.monotonic() < end, "the first verify never reached its check"
        time.sleep(0.05)
    return process, release


def test_verify_running_refuses_a_second_verify_of_the_task(claimed, store, capsys, tmp_path):  # noqa: F811
    process, release = start_verify(claimed, tmp_path)
    try:
        holder = json.loads((state_dir(claimed) / "locks" / f"verify-{TASK}.holder").read_text())
        if sys.platform != "win32":  # a Windows venv launcher has its own pid
            assert holder["pid"] == process.pid
        before = store.read_task(TASK)
        code, out = cli(capsys, "task", "verify", TASK)
        assert code == 3, out
        assert out["error"]["code"] == "verify_running"
        assert f"pid {holder['pid']}" in out["error"]["message"]
        assert holder["started_at"] in out["error"]["message"]
        assert store.read_task(TASK) == before
        # Manual evidence runs nothing, so the lock does not stop it.
        evidence = tmp_path / "seen.txt"
        evidence.write_text("looked at it\n")
        assert cli(capsys, "task", "verify", TASK, "--manual", "AC-02", "--evidence", str(evidence))[0] == 0
    finally:
        release.touch()
        process.communicate(timeout=60)
    assert process.returncode == 0


def test_verify_running_is_released_when_the_verify_is_killed(claimed, store, capsys, tmp_path):  # noqa: F811
    process, release = start_verify(claimed, tmp_path)
    process.kill()
    process.communicate(timeout=60)
    release.touch()  # let the orphaned check end
    configure(claimed)
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["checks"]["status"] == "passed"


def test_verify_running_does_not_outlive_a_verify(claimed, capsys):  # noqa: F811
    configure(claimed)
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    assert not (state_dir(claimed) / "locks" / f"verify-{TASK}.holder").exists()


# --- shared lock ([verify] exclusive) ------------------------------------------------------------


def held_by_other(repo):
    holder = locks.shared_verify(state_dir(repo), OTHER)
    holder.__enter__()
    return holder


def test_verify_exclusive_waits_for_the_other_task(claimed, store, capsys, monkeypatch):  # noqa: F811
    configure(claimed, exclusive=True)
    holder = held_by_other(claimed)
    waits = []

    def release(seconds):
        waits.append(seconds)
        assert store.read_task(TASK)["checks"] is None  # nothing ran while waiting
        holder.__exit__(None, None, None)

    monkeypatch.setattr(locks, "_sleep", release)
    assert main(["task", "verify", TASK, "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["ok"]
    assert len(waits) == 1
    assert f"waiting for the verify of {OTHER}" in captured.err
    assert "since " in captured.err
    assert store.read_task(TASK)["checks"]["status"] == "passed"


def test_verify_exclusive_gives_up_after_the_limit(claimed, store, capsys, monkeypatch):  # noqa: F811
    configure(claimed, exclusive=True)
    monkeypatch.setattr(locks, "VERIFY_WAIT_SECONDS", 0.4)
    monkeypatch.setattr(locks, "VERIFY_NOTICE_SECONDS", 0.15)
    monkeypatch.setattr(locks, "VERIFY_POLL_SECONDS", 0.02)
    holder = held_by_other(claimed)
    try:
        assert main(["task", "verify", TASK, "--json"]) == 3
    finally:
        holder.__exit__(None, None, None)
    captured = capsys.readouterr()
    error = json.loads(captured.out)["error"]
    assert error["code"] == "verify_busy"
    assert OTHER in error["message"]
    assert 2 <= captured.err.count(f"waiting for the verify of {OTHER}") <= 4  # once, then every interval
    assert store.read_task(TASK)["checks"] is None


def forbid_waiting(monkeypatch):
    def fail(_seconds):
        raise AssertionError("waited for the shared verify lock with nothing to run")

    monkeypatch.setattr(locks, "_sleep", fail)


def test_verify_exclusive_with_everything_proven_does_not_wait(claimed, store, capsys, monkeypatch):  # noqa: F811
    configure(claimed, exclusive=True)
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    holder = held_by_other(claimed)
    forbid_waiting(monkeypatch)
    try:
        code, out = cli(capsys, "task", "verify", TASK)
    finally:
        holder.__exit__(None, None, None)
    assert code == 0, out
    assert out["data"]["ran"] == [] and out["data"]["reused"]


def test_verify_exclusive_waits_when_a_check_has_to_run(claimed, store, capsys, monkeypatch, tmp_path):  # noqa: F811
    configure(claimed, exclusive=True)
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    ran = tmp_path / "ran"
    configure(claimed, check=marking(ran), exclusive=True)  # a changed check is not proven
    holder = held_by_other(claimed)
    waits = []

    def release(seconds):
        waits.append(seconds)
        assert not ran.exists()
        holder.__exit__(None, None, None)

    monkeypatch.setattr(locks, "_sleep", release)
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    assert len(waits) == 1 and ran.exists()


def test_verify_exclusive_force_waits_even_when_proven(claimed, store, capsys, monkeypatch):  # noqa: F811
    configure(claimed, exclusive=True)
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    holder = held_by_other(claimed)
    waits = []

    def release(seconds):
        waits.append(seconds)
        holder.__exit__(None, None, None)

    monkeypatch.setattr(locks, "_sleep", release)
    code, out = cli(capsys, "task", "verify", TASK, "--force")
    assert code == 0, out
    assert len(waits) == 1 and out["data"]["ran"]


def test_verify_exclusive_never_runs_a_check_without_the_lock(claimed, store, capsys, monkeypatch):  # noqa: F811
    configure(claimed, exclusive=True)
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    holder = held_by_other(claimed)
    holders = state_dir(claimed) / "locks" / "verify.holder"
    real = runner.run
    seen = []

    def checking(*args, **kwargs):
        seen.append(json.loads(holders.read_text())["task"])  # who holds the shared lock when it runs
        return real(*args, **kwargs)

    def change_then_release(_seconds):
        configure(claimed, check='python -c "print(1)"', exclusive=True)  # changed while waiting
        holder.__exit__(None, None, None)

    monkeypatch.setattr(runner, "run", checking)
    monkeypatch.setattr(locks, "_sleep", change_then_release)
    configure(claimed, check='python -c "pass  "', exclusive=True)
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    assert seen and set(seen) == {TASK}


def test_verify_exclusive_off_ignores_the_shared_lock(claimed, capsys):  # noqa: F811
    configure(claimed)
    holder = held_by_other(claimed)
    try:
        assert cli(capsys, "task", "verify", TASK)[0] == 0
    finally:
        holder.__exit__(None, None, None)


def test_verify_exclusive_off_does_not_affect_check(claimed, capsys):  # noqa: F811
    configure(claimed)
    holder = held_by_other(claimed)
    try:
        assert cli(capsys, "check")[0] == 0
    finally:
        holder.__exit__(None, None, None)


def test_verify_exclusive_queues_check(claimed, capsys, monkeypatch):  # noqa: F811
    configure(claimed, exclusive=True)
    holder = held_by_other(claimed)
    waits = []

    def release(seconds):
        waits.append(seconds)
        holder.__exit__(None, None, None)

    monkeypatch.setattr(locks, "_sleep", release)
    try:
        assert cli(capsys, "check")[0] == 0
    finally:
        if not waits:
            holder.__exit__(None, None, None)
    assert len(waits) == 1


def test_verify_exclusive_rejects_a_task_that_was_blocked_while_waiting(
        claimed, store, capsys, monkeypatch):  # noqa: F811
    configure(claimed, exclusive=True)
    holder = held_by_other(claimed)

    def block_and_release(_seconds):
        assert main(["task", "block", TASK, "--reason", "stop"]) == 0
        holder.__exit__(None, None, None)

    monkeypatch.setattr(locks, "_sleep", block_and_release)
    assert main(["task", "verify", TASK, "--json"]) != 0
    assert store.read_task(TASK)["checks"] is None


# --- [verify] ready -------------------------------------------------------------------------------


def test_environment_not_ready_runs_no_check_and_records_nothing(
        claimed, store, capsys, tmp_path):  # noqa: F811
    ran = tmp_path / "ran"
    configure(claimed, check=marking(ran), ready=FAILS)
    before = store.read_task(TASK)
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 3, out
    error = out["error"]
    assert error["code"] == "environment_not_ready"
    assert "never start shared services" in error["next"]
    assert error["message"] == (f"the environment is not ready (`{FAILS}` failed): start it, then verify again")
    assert not ran.exists()
    assert store.read_task(TASK) == before
    evidence = Path(error["details"][0].removeprefix("evidence: "))
    text = evidence.read_text()
    assert "connection refused" in text and "exit code: 2" in text


def test_environment_not_ready_fails_check_the_same_way(claimed, capsys, tmp_path):  # noqa: F811
    ran = tmp_path / "ran"
    configure(claimed, check=marking(ran), ready=FAILS)
    code, out = cli(capsys, "check")
    assert code == 3, out
    assert out["error"]["code"] == "environment_not_ready"
    assert "connection refused" in "\n".join(out["error"]["details"])
    assert not ran.exists()


@pytest.mark.parametrize("ready, reason", [
    ("swfactory-no-such-program", "swfactory-no-such-program"),
    ("make a && make b", "without a shell"),
    ('python -c "import time; time.sleep(30)"', "timed out"),
])
def test_environment_not_ready_when_it_cannot_run_or_times_out(
        claimed, capsys, monkeypatch, ready, reason):  # noqa: F811
    monkeypatch.setattr(task_execution, "READY_TIMEOUT_SECONDS", 0.5)
    configure(claimed, ready=ready)
    code, out = cli(capsys, "check")
    assert out["error"]["code"] == "environment_not_ready", out
    assert reason in "\n".join(out["error"]["details"])


def test_environment_not_ready_output_is_masked(claimed, capsys):  # noqa: F811
    secret = "ghp_" + "a1B2" * 9
    configure(claimed, ready=f"python -c \"import sys; print('{secret}'); sys.exit(1)\"")
    for argv in (("check",), ("task", "verify", TASK)):
        _, out = cli(capsys, *argv)
        assert out["error"]["code"] == "environment_not_ready"
        assert secret not in json.dumps(out)
    for path in (state_dir(claimed) / "evidence" / TASK).rglob("ready.txt"):
        assert secret not in path.read_text()


def test_environment_not_ready_passing_changes_nothing(claimed, store, capsys, tmp_path):  # noqa: F811
    ran = tmp_path / "ready-ran"
    configure(claimed, ready=marking(ran))
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert ran.exists()
    record = store.read_task(TASK)
    assert record["checks"]["results"] == {"test": "passed"}
    assert not list((state_dir(claimed) / "evidence" / TASK).rglob("ready.txt"))
    assert len(list((state_dir(claimed) / "evidence" / TASK).iterdir())) == 1
    assert cli(capsys, "check")[1]["data"]["passed"]


def test_environment_not_ready_uses_its_cwd(claimed, capsys):  # noqa: F811
    configure(claimed)
    with (claimed.root / ".factory/config.toml").open("a") as file:
        file.write('ready = { command = "python -c pass", cwd = "no-such-folder" }\n')
    _, out = cli(capsys, "check")
    assert out["error"]["code"] == "environment_not_ready"
    assert "no-such-folder" in "\n".join(out["error"]["details"])
