"""Verify runs that can be bounded, followed and partly repeated: timeout, live output, `--only`
and `--failed`."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from conftest import git
from test_claim_launch import TASK
from test_finish import failing_gates, finish
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_shared_verification import command, define
from test_verify import claimed as claimed  # noqa: F401
from test_verify import cli, configure
from test_verify import store as store  # noqa: F401

from swfactory import runner, tasks
from swfactory.cli import main

# A check that starts a child which keeps appending to the file given, then hangs.
HANG = """\
import subprocess, sys, time
beat = "import sys, time\\nwhile True:\\n    open(sys.argv[1], 'a').write('.'); time.sleep(0.05)"
subprocess.Popen([sys.executable, "-c", beat, sys.argv[1]])
print("started", flush=True)
time.sleep(60)
"""
# A check that prints a line and then passes only once its evidence file already holds it, masked.
FOLLOW = """\
import sys, time
from pathlib import Path
print("token=hunter2 first line", flush=True)
for _ in range(200):
    for path in Path(sys.argv[1]).rglob("execution-1.txt"):
        text = path.read_text(encoding="utf-8")
        if "first line" in text and "hunter2" not in text:
            sys.exit(0)
    time.sleep(0.05)
sys.exit(1)
"""
KEY = "print('-----BEGIN RSA PRIVATE KEY-----'); print('MIIEabc'); print('-----END RSA PRIVATE KEY-----')"


def script(tmp_path, name, source, *args):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return " ".join(["python", f'"{path.as_posix()}"', *(f'"{Path(a).as_posix()}"' for a in args)])


def flaky(counter, flag):
    """A command that counts its runs and passes only when `flag` exists."""
    return ('python -c "from pathlib import Path; import sys; p=Path(sys.argv[1]); '
            "p.write_text(str(int(p.read_text())+1) if p.exists() else '1'); "
            f'raise SystemExit(0 if Path(sys.argv[2]).exists() else 1)" "{counter.as_posix()}" "{flag.as_posix()}"')


def toml_checks(repo, body):
    (repo.root / ".factory").mkdir(exist_ok=True)
    (repo.root / ".factory/config.toml").write_text(f"schema_version = 1\n{body}\n", encoding="utf-8")


def evidence(store, record, name):
    return (store.root / record["checks"]["evidence"][name]).read_text(encoding="utf-8")


def assert_stopped(beat):
    assert beat.exists()
    time.sleep(0.2)  # the kill takes effect
    size = beat.stat().st_size
    time.sleep(0.2)  # four of the beat's 0.05 s periods
    assert beat.stat().st_size == size


@pytest.fixture
def fast_minutes(monkeypatch):
    """A configured "minute" lasts one second."""
    monkeypatch.setattr(runner, "SECONDS_PER_MINUTE", 1)


def test_verify_timeout_kills_the_process_tree_and_fails(claimed, store, capsys, tmp_path, fast_minutes):
    beat = tmp_path / "beat"
    hang = script(tmp_path, "hang.py", HANG, beat)
    toml_checks(claimed, f"[checks]\ntest = {{ command = '{hang}', timeout_minutes = 5 }}")
    started = time.monotonic()
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert time.monotonic() - started < 30
    record = store.read_task(TASK)
    assert record["checks"]["results"] == {"test": "failed"}
    text = evidence(store, record, "test")
    assert "started" in text and text.rstrip().endswith("timed out after 5 minutes")
    assert_stopped(beat)


def test_verify_timeout_default_applies_to_checks_and_ac_commands(claimed, store, capsys, fast_minutes):
    sleep = 'python -c "import time; time.sleep(60)"'
    toml_checks(claimed, f"[verify]\ntimeout_minutes = 1\n[checks]\ntest = '{sleep}'")
    define(claimed, {"AC-01": sleep, "AC-02": "manual"})
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["checks"]["results"] == {"test": "failed"}
    assert record["acceptance"]["AC-01"]["status"] == "failed"
    for run in record["verification_runs"]:
        assert "timed out after 1 minute" in (store.root / run["evidence"]).read_text(encoding="utf-8")


def test_verify_timeout_of_swfactory_check(claimed, capsys, tmp_path, fast_minutes):
    beat = tmp_path / "beat"
    hang = script(tmp_path, "hang.py", HANG, beat)
    toml_checks(claimed, f"[checks]\ntest = {{ command = '{hang}', timeout_minutes = 3 }}")
    code, out = cli(capsys, "check")
    assert code == 0, out
    result = out["data"]["checks"]["test"]
    assert result["status"] == "failed" and "timed out after 3 minutes" in result["output"]
    assert_stopped(beat)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGTERM to catch")
def test_verify_timeout_runner_stops_its_tree_when_terminated(claimed, tmp_path):
    beat = tmp_path / "beat"
    configure(claimed, {"test": script(tmp_path, "hang.py", HANG, beat)})
    process = subprocess.Popen([sys.executable, "-c", "import sys; from swfactory.cli import main; sys.exit(main())",
                                "check"], cwd=claimed.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while not beat.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30) == 128 + signal.SIGTERM
    finally:
        process.kill()
    assert_stopped(beat)


def test_verify_live_output_reaches_the_evidence_before_the_check_ends(claimed, store, capsys, tmp_path):
    configure(claimed, {"test": script(tmp_path, "follow.py", FOLLOW, store.root / "evidence")})
    code = main(["task", "verify", TASK, "--json"])
    streams = capsys.readouterr()
    assert code == 0 and json.loads(streams.out)["ok"]
    record = store.read_task(TASK)
    assert record["checks"]["results"] == {"test": "passed"}
    text = evidence(store, record, "test")
    assert "--- output ---" in text and "first line" in text and "hunter2" not in text
    path = store.root / record["checks"]["evidence"]["test"]
    assert f"verify: running check:test (output: {path})" in streams.err


def test_verify_live_output_masks_a_secret_that_spans_lines(claimed, store, capsys):
    configure(claimed, {"test": f'python -c "{KEY}"'})
    cli(capsys, "task", "verify", TASK)
    assert "MIIEabc" not in evidence(store, store.read_task(TASK), "test")


def test_verify_live_output_merges_stderr_and_closes_stdin(claimed, store, capsys):
    configure(claimed, {"test": 'python -c "import sys; sys.stderr.write(\'oops\'); print(len(sys.stdin.read()))"'})
    cli(capsys, "task", "verify", TASK)
    text = evidence(store, store.read_task(TASK), "test")
    output = text.split("--- output ---\n", 1)[1]
    assert "oops" in output and "0\n" in output


def test_verify_live_output_of_swfactory_check_is_not_kept(claimed, capsys, monkeypatch, tmp_path):
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    configure(claimed, {"test": 'python -c "print(1)"'})
    code = main(["check", "--json"])
    streams = capsys.readouterr()
    assert code == 0 and json.loads(streams.out)["data"]["passed"]
    assert f"check: running test (output: {folder}{os.sep}" in streams.err
    assert not list(folder.iterdir())


def two_checks(claimed, tmp_path):
    lint, test, flag = tmp_path / "lint", tmp_path / "test", tmp_path / "flag"
    configure(claimed, {"lint": command(lint), "test": flaky(test, flag)})
    return lint, test, flag


def test_verify_failed_runs_only_what_did_not_pass(claimed, store, capsys, tmp_path):
    lint, test, flag = two_checks(claimed, tmp_path)
    cli(capsys, "task", "verify", TASK)
    first = store.read_task(TASK)
    assert first["checks"]["status"] == "failed"
    flag.touch()
    code, out = cli(capsys, "task", "verify", TASK, "--failed")
    assert code == 0, out
    assert lint.read_text() == "1" and test.read_text() == "2"
    record = store.read_task(TASK)
    assert record["checks"]["status"] == "passed"
    assert record["checks"]["results"] == {"lint": "passed", "test": "passed"}
    assert record["checks"]["evidence"]["lint"] == first["checks"]["evidence"]["lint"]
    assert record["acceptance"]["AC-01"]["status"] == "verified"
    assert [e["id"] for e in out["data"]["executions"]] == ["check:lint", "check:test", "ac:AC-01"]


def test_verify_failed_without_an_earlier_run_runs_everything(claimed, store, capsys, tmp_path):
    lint, test, flag = two_checks(claimed, tmp_path)
    flag.touch()
    cli(capsys, "task", "verify", TASK, "--failed")
    assert lint.read_text() == "1" and test.read_text() == "1"
    assert store.read_task(TASK)["checks"]["status"] == "passed"
    code, out = cli(capsys, "task", "verify", TASK, "--failed")
    assert code == 0 and lint.read_text() == "1" and test.read_text() == "1"
    assert any("nothing to run" in w for w in out["warnings"])


def test_verify_failed_runs_again_what_ran_on_an_older_commit(claimed, store, capsys, tmp_path):
    lint, test, flag = two_checks(claimed, tmp_path)
    flag.touch()
    cli(capsys, "task", "verify", TASK)
    workspace = tasks.workspace_path(store.read_task(TASK))
    claimed.commit("src/a.py", "A = 1\n", "Add a", cwd=workspace)
    cli(capsys, "task", "verify", TASK, "--failed")
    assert lint.read_text() == "2" and test.read_text() == "2"
    assert store.read_task(TASK)["checks"]["status"] == "passed"


def test_verify_failed_replaces_results_taken_with_uncommitted_changes(claimed, store, capsys, tmp_path):
    lint, test, flag = two_checks(claimed, tmp_path)
    flag.touch()
    workspace = tasks.workspace_path(store.read_task(TASK))
    claimed.commit("src/a.py", "A = 1\n", "Add a", cwd=workspace)
    (workspace / "src/a.py").write_text("A = 2\n")
    cli(capsys, "task", "verify", TASK)
    git("checkout", "--", "src/a.py", cwd=workspace)
    cli(capsys, "task", "verify", TASK, "--only", "test")
    assert store.read_task(TASK)["checks"]["dirty"] is True  # lint still ran on the edited tree
    cli(capsys, "task", "verify", TASK, "--failed")
    assert lint.read_text() == "2" and test.read_text() == "2"
    assert store.read_task(TASK)["checks"]["dirty"] is False


def test_verify_only_leaves_older_results_stale(claimed, store, capsys, tmp_path):
    lint, test, flag = two_checks(claimed, tmp_path)
    flag.touch()
    cli(capsys, "task", "verify", TASK)
    old = store.read_task(TASK)["checks"]["commit"]
    workspace = tasks.workspace_path(store.read_task(TASK))
    claimed.commit("src/a.py", "A = 1\n", "Add a", cwd=workspace)
    code, out = cli(capsys, "task", "verify", TASK, "--only", "test")
    assert code == 0, out
    assert lint.read_text() == "1" and test.read_text() == "2"
    record = store.read_task(TASK)
    commits = {run["id"]: run["commit"] for run in record["verification_runs"]}
    assert commits["check:lint"] == commits["ac:AC-01"] == old != commits["check:test"]
    assert record["checks"]["status"] == "stale"
    assert record["acceptance"]["AC-01"]["status"] == "stale"
    warning = next(w for w in out["warnings"] if "--failed" in w)
    assert "check:lint" in warning and "ac:AC-01" in warning and "check:test" not in warning


def test_verify_only_never_lets_a_task_finish(ready_to_finish, capsys):
    ready_to_finish["repo"].commit("src/b.py", "B = 1\n", "Change behavior", cwd=ready_to_finish["workspace"])
    cli(capsys, "task", "verify", TASK, "--only", "test")
    details = failing_gates(capsys)
    assert "the project checks are stale, not passed" in details
    assert "AC-01 is stale, not verified" in details


def test_verify_only_on_the_same_commit_keeps_the_task_finishable(ready_to_finish, capsys):
    cli(capsys, "task", "verify", TASK, "--only", "test,ac:AC-01")
    code, out = finish(capsys)
    assert code == 0, out


@pytest.mark.parametrize("change", ["command", "policy"])
def test_verify_only_discards_results_of_a_changed_plan(claimed, store, capsys, tmp_path, change):
    lint, test, flag = two_checks(claimed, tmp_path)
    flag.touch()
    cli(capsys, "task", "verify", TASK)
    if change == "command":
        define(claimed, {"AC-01": 'python -c "print(2)"', "AC-02": "manual"})
    else:
        path = claimed.root / ".factory/config.toml"
        path.write_text(path.read_text() + '[memory]\nbehavior_paths = ["docs/**"]\n')
    code, out = cli(capsys, "task", "verify", TASK, "--only", "test")
    assert code == 0, out
    record = store.read_task(TASK)
    assert [run["id"] for run in record["verification_runs"]] == ["check:test"]
    assert record["checks"]["status"] == "not_run"
    assert record["acceptance"]["AC-01"] == {"status": "pending", "evidence": None}
    assert any("full verify" in w for w in out["warnings"])


def test_verify_only_accepts_ids_and_check_names(claimed, store, capsys, tmp_path):
    lint, test, flag = two_checks(claimed, tmp_path)
    code, out = cli(capsys, "task", "verify", TASK, "--only", "check:lint, ac:AC-01")
    assert code == 0, out
    assert lint.read_text() == "1" and not test.exists()
    assert [e["id"] for e in out["data"]["executions"]] == ["check:lint", "ac:AC-01"]


def test_verify_only_refuses_an_unknown_id(claimed, capsys, tmp_path):
    lint, _, _ = two_checks(claimed, tmp_path)
    code, out = cli(capsys, "task", "verify", TASK, "--only", "lint,nope")
    assert code == 2, out
    assert out["error"]["code"] == "verification_unknown_id"
    assert "'nope'" in out["error"]["message"]
    assert out["error"]["details"] == ["check:lint", "check:test", "ac:AC-01"]
    assert not lint.exists()


@pytest.mark.parametrize("argv", [
    ["--only", "test", "--plan"], ["--only", "test", "--manual", "AC-02", "--evidence", "x"],
    ["--failed", "--plan"], ["--failed", "--manual", "AC-02", "--evidence", "x"],
    ["--only", "test", "--failed"], ["--only", " , "],
])
def test_verify_only_usage_errors(claimed, capsys, argv):
    code, out = cli(capsys, "task", "verify", TASK, *argv)
    assert code == 2, out
    assert out["error"]["code"] == "usage_error"
