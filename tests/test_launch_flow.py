"""The whole launch, end to end (POSIX): claim, launch, the fake Orca runs the terminal command, the real
launcher supervises the fake agent, status sees it alive, stop ends it, and the task is interrupted."""

import json
import sys
from pathlib import Path

import pytest
from conftest import TASK, cli
from launcher_support import FAKE_AGENT, fake_environment, wait_for, wait_for_status

from swfactory.adapters.agents import commands as agents
from swfactory.app.agents import run_control, spawn
from swfactory.core import system
from swfactory.store import runs
from swfactory.store.state import TaskStore

pytestmark_posix = pytest.mark.skipif(sys.platform == "win32", reason="the fake Orca runs the command in a POSIX shell")


@pytestmark_posix
def test_launch_runs_the_agent_in_the_terminal_orca_opened(project, fake_orca, monkeypatch, tmp_path, capsys):
    for name, value in fake_environment(tmp_path / "unused").items():
        if name.startswith("SWFACTORY_") and name != "SWFACTORY_STATE":
            monkeypatch.setenv(name, value)
    monkeypatch.delenv("SWFACTORY_STATE", raising=False)
    seen = tmp_path / "agent.json"
    monkeypatch.setenv("FAKE_AGENT_OUT", str(seen))
    monkeypatch.setenv("FAKE_ORCA_EXEC", "1")
    state = project.root / ".factory" / "state"
    assert FAKE_AGENT.is_file()
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 0, out
    run_id = out["data"]["run"]
    try:
        run = wait_for_status(state, run_id, "running", timeout=60)
        assert run["wrapper"]["pid"] and run["child"]["pid"]
        wait_for(seen.exists, 30, "the agent to start")
        started = json.loads(wait_for(lambda: seen.read_text() or None, 30, "the agent's report"))
        assert started["run"] == run_id and started["cwd"] == run["cwd"]
        # the real prompt, from the side file
        assert started["argv"][-1].splitlines()[0] == f"/factory-build {TASK} --reviewer claude"
        assert "Write to the person in English" in started["argv"][-1]
        assert not (state / "runs" / f"{run_id}.prompt").exists()
        _, shown = cli(capsys, "status")
        assert next(t for t in shown["data"]["tasks"] if t["id"] == TASK)["liveness"] == "alive"
        # The launcher keeps its lock file locked: a caller that cannot see its PID (an agent's sandbox with its
        # own PID namespace) still finds it alive.
        alive = Path(run["wrapper"]["alive"])
        assert alive == runs.alive_path(state, run_id) and system.lock_held(alive) is True
        with monkeypatch.context() as sandbox:
            sandbox.setattr(system, "process_start", lambda pid: None)
            assert runs.liveness(runs.read(state, run_id)) == "alive"
        assert run_control.stop(state, run_id) is True
        wait_for(lambda: system.lock_held(alive) is False, 15, "the launcher to release its lock as it exits")
        assert runs.read(state, run_id)["end_reason"] == "stopped"
        _, shown = cli(capsys, "status")
        assert next(t for t in shown["data"]["tasks"] if t["id"] == TASK)["state"] == "interrupted"
        assert TaskStore(state).read_task(TASK)["state"] == "interrupted"
    finally:
        run_control.stop(state, run_id)


def test_launcher_command_prefers_the_running_swfactory_then_python_then_path(monkeypatch, tmp_path):
    monkeypatch.setattr(agents.shutil, "which", lambda name: "/usr/bin/swfactory")
    tail = ["agent", "run", "--run", "r-1"]
    program = tmp_path / "swfactory"
    program.write_text("")
    monkeypatch.setattr(sys, "argv", [str(program), "status"])
    assert spawn.launcher_argv("r-1") == [str(program.resolve()), *tail]
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "__main__.py")])  # python -m swfactory
    assert spawn.launcher_argv("r-1") == [sys.executable, "-m", "swfactory", *tail]
    monkeypatch.setattr(sys, "argv", ["pytest"])
    assert spawn.launcher_argv("r-1") == ["/usr/bin/swfactory", *tail]
    monkeypatch.setattr(agents.shutil, "which", lambda name: None)
    assert spawn.launcher_argv("r-1") == [sys.executable, "-m", "swfactory", *tail]
