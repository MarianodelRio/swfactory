"""`swfactory agent run` and its control channel, without a terminal (so on every OS), and the pure
parts of the launcher."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from launcher_support import (
    agent_command,
    fake_environment,
    make_run,
    resumed_argv,
    run_to_end,
    start_waiting_agent,
    wait_for,
    without_hooks,
)

from swfactory.adapters.agents import commands as agents
from swfactory.app.agents import run_control
from swfactory.core import system
from swfactory.core.output import FactoryError
from swfactory.store import runs
from swfactory.supervisor import launcher


def test_pure_helpers():
    assert launcher.exit_fields(3) == {"exit_code": 3, "signal": None}
    assert launcher.exit_fields(-9) == {"exit_code": None, "signal": 9}
    assert launcher.shell_code({"exit_code": 3, "signal": None}) == 3
    assert launcher.shell_code({"exit_code": None, "signal": 9}) == 137
    assert launcher.shell_code({"exit_code": None, "signal": None}) == 0
    run = {"subject": {"id": "CHG-1-01"}, "role": "lead", "provider": "claude", "id": "CHG-1-01-lead-1",
           "control": {"port": 5, "token": "secret-token"}}
    assert "secret-token" not in launcher.banner(run) and "CHG-1-01" in launcher.banner(run)
    assert "token" not in run_control.public(run)["control"] and run_control.public(run)["control"]["port"] == 5
    assert launcher.title_sequence("12.1 · lead\x1b]0;x") == "\x1b]0;12.1 · lead]0;x\x07"


def test_grace_seconds(monkeypatch):
    monkeypatch.setenv(run_control.GRACE_VARIABLE, "0.5")
    assert run_control.grace_seconds() == 0.5
    monkeypatch.setenv(run_control.GRACE_VARIABLE, "soon")
    assert run_control.grace_seconds() == run_control.DEFAULT_GRACE


@pytest.mark.integration
def test_the_agent_runs_with_the_run_in_its_environment_and_its_exit_code_is_ours(tmp_path):
    state, work = tmp_path / "state", tmp_path / "work"
    work.mkdir()
    run = make_run(state, work)
    seen = tmp_path / "seen.json"
    done = run_to_end(state, run["id"], FAKE_AGENT_EXIT="3", FAKE_AGENT_OUT=str(seen))
    assert done.returncode == 3, done.stderr
    assert "CHG-0012-01 · lead · claude" in done.stdout
    record = runs.read(state, run["id"])
    assert (record["status"], record["end_reason"], record["exit_code"], record["signal"]) == (
        "finished", "exited", 3, None)
    assert record["agent_state"] == "ended" and record["control"] is None and record["ended_at"]
    assert record["wrapper"]["pid"] and record["child"]["pid"] and record["started_at"]
    assert record["session_id"] and record["restarts"] == 0
    saw = json.loads(seen.read_text())
    assert saw["run"] == run["id"] and saw["state"] == str(state)
    assert without_hooks(saw["argv"]) == [
        "--session-id", record["session_id"], "--model", "opus", "--effort", "high", "--", "do the work"]
    assert saw["cwd"] == str(work.resolve()) or saw["cwd"] == str(work)


@pytest.mark.integration
@pytest.mark.parametrize("provider", ["claude", "codex", "antigravity"])
def test_a_launch_passes_the_hooks_that_call_agent_event(tmp_path, provider):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, provider)
    seen = tmp_path / "seen.json"
    assert run_to_end(state, run["id"], FAKE_AGENT_EXIT="0", FAKE_AGENT_OUT=str(seen)).returncode == 0
    argv = json.loads(seen.read_text())["argv"]
    if provider == "claude":
        hooks = json.loads(argv[argv.index("--settings") + 1])["hooks"]
        assert set(hooks) == set(agents.CLAUDE_EVENTS)
        assert "agent-event Stop" in hooks["Stop"][0]["hooks"][0]["command"].replace("'", "")
    elif provider == "antigravity":
        hooks_dir = Path(argv[argv.index("--add-dir") + 1])
        hooks = json.loads((hooks_dir / ".agents" / "hooks.json").read_text(encoding="utf-8"))["swfactory"]
        assert set(hooks) == {"SessionStart", "PreInvocation", "Stop", "PreToolUse", "PostToolUse"}
        assert "agent-event antigravity.Stop" in hooks["Stop"][0]["command"].replace("'", "")
    else:
        assert "--dangerously-bypass-hook-trust" in argv
        assert sum(1 for a in argv if a.startswith("hooks.")) == len(agents.CODEX_EVENTS)


@pytest.mark.integration
def test_codex_has_no_session_id_until_a_hook_tells(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, "codex")
    seen = tmp_path / "seen.json"
    assert run_to_end(state, run["id"], FAKE_AGENT_EXIT="0", FAKE_AGENT_OUT=str(seen)).returncode == 0
    assert without_hooks(json.loads(seen.read_text())["argv"]) == [
        "-m", "opus", "-c", 'model_reasoning_effort="high"', "do the work"]
    assert runs.read(state, run["id"])["session_id"] is None


@pytest.mark.integration
def test_the_launcher_uses_the_real_prompt_from_the_side_file_once(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    real = "do the work, password: hunter2hunter2"
    runs.put_prompt(state, run["id"], real)
    seen = tmp_path / "seen.json"
    assert run_to_end(state, run["id"], FAKE_AGENT_EXIT="0", FAKE_AGENT_OUT=str(seen)).returncode == 0
    assert json.loads(seen.read_text())["argv"][-1] == real
    assert not (state / "runs" / f"{run['id']}.prompt").exists()  # read once, then gone
    assert not (state / "runs" / f"{run['id']}.prompt.md").exists()
    seen.unlink()
    assert run_to_end(state, run["id"], FAKE_AGENT_EXIT="0", FAKE_AGENT_OUT=str(seen)).returncode == 0
    assert json.loads(seen.read_text())["argv"][-1] == "do the work"  # without it, the record's copy


@pytest.mark.integration
def test_long_prompt_spills_to_a_redacted_file_and_launches_pointer(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    long_prompt = ("do the work " * 2500) + "password: hunter2hunter2"
    assert len(long_prompt.encode("utf-8")) > runs.PROMPT_LIMIT
    runs.put_prompt(state, run["id"], long_prompt)
    seen = tmp_path / "seen.json"
    assert run_to_end(state, run["id"], FAKE_AGENT_EXIT="0", FAKE_AGENT_OUT=str(seen)).returncode == 0
    argv = json.loads(seen.read_text())["argv"]
    side = (state / "runs" / f"{run['id']}.prompt.md").resolve()
    expected_pointer = (
        f"Your full instructions for this run ({run['id']}) are in {side}. "
        "Read that whole file before doing anything else and follow it exactly."
    )
    assert argv[-1] == expected_pointer
    assert "do the work" not in argv[-1]
    written = side.read_text(encoding="utf-8")
    assert "do the work" in written and "hunter2hunter2" not in written


@pytest.mark.integration
@pytest.mark.parametrize("provider", ["claude", "codex", "antigravity"])
def test_a_run_with_a_resume_session_resumes_it_at_its_first_start(tmp_path, provider):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, provider, resume_session="sess-9")
    seen = tmp_path / "seen.json"
    assert run_to_end(state, run["id"], FAKE_AGENT_EXIT="0", FAKE_AGENT_OUT=str(seen)).returncode == 0
    argv = json.loads(seen.read_text())["argv"]
    if provider == "claude":
        assert argv[:2] == ["--resume", "sess-9"]
    elif provider == "antigravity":
        assert argv[:2] == ["--conversation", "sess-9"]
    else:
        assert argv[:2] == ["resume", "sess-9"]
    assert argv[-1] == "do the work"
    assert runs.read(state, run["id"])["session_id"] == "sess-9"


@pytest.mark.integration
def test_a_missing_program_is_a_launch_failure(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    done = run_to_end(state, run["id"], SWFACTORY_CLAUDE=json.dumps([str(tmp_path / "no-such-agent")]))
    assert done.returncode == 1 and "launch_failed" in done.stderr
    record = runs.read(state, run["id"])
    assert (record["status"], record["end_reason"]) == ("finished", "launch_failed") and record["error"]


@pytest.mark.integration
def test_a_missing_run_and_a_busy_run(tmp_path):
    state = tmp_path / "state"
    missing = run_to_end(state, "nope-1")
    assert missing.returncode == 3 and "run_not_found" in missing.stderr
    run = make_run(state, tmp_path)
    runs.update(state, run["id"], lambda r: r.update(status="running", wrapper={
        "pid": os.getpid(), "start": system.process_start(os.getpid())}))
    busy = run_to_end(state, run["id"], FAKE_AGENT_EXIT="0")
    assert busy.returncode == 4 and "run_busy" in busy.stderr
    assert runs.read(state, run["id"])["status"] == "running"  # nothing was touched


@pytest.mark.integration
def test_control_channel_status_wrong_token_and_stop(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    wrapper = start_waiting_agent(state, run["id"])
    try:
        record = wait_for(lambda: (r := runs.read(state, run["id"])) and r["child"] and r["control"] and r,
                          what="start")
        assert record["status"] == "running" and record["control"]["token"]
        assert run_control.control(record, "status")["run"]["status"] == "running"
        assert "token" not in run_control.control(record, "status")["run"]["control"]
        bad = {**record, "control": {**record["control"], "token": "wrong"}}
        assert run_control.control(bad, "stop") == {"ok": False, "error": "bad_token"}
        assert run_control.control(bad, "restart", "hi")["ok"] is False
        assert runs.read(state, run["id"])["status"] == "running"  # a wrong token does nothing
        answer = run_control.control(record, "stop")
        assert answer["ok"] and answer["run"]["status"] == "finished" and answer["run"]["end_reason"] == "stopped"
        wait_for(lambda: wrapper.poll() is not None, what="the wrapper to end")
        done = runs.read(state, run["id"])
        assert done["end_reason"] == "stopped" and done["control"] is None
        assert not system.process_alive(record["child"]["pid"], record["child"]["start"])
    finally:
        wrapper.kill()
        wrapper.wait()
    with pytest.raises(FactoryError) as exc:
        run_control.control(runs.read(state, run["id"]), "status")
    assert exc.value.code == "run_unreachable"


@pytest.mark.integration
def test_a_stubborn_agent_is_killed_after_the_grace(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    ready = tmp_path / "ready.json"  # the fake writes it once its signal handlers are in place
    wrapper = start_waiting_agent(state, run["id"], FAKE_AGENT_STUBBORN="1", FAKE_AGENT_OUT=str(ready))
    try:
        wait_for(ready.exists, what="the agent to be ready")
        record = wait_for(lambda: (r := runs.read(state, run["id"])) and r["child"] and r["control"] and r,
                          what="start")
        assert run_control.control(record, "stop")["ok"]
        wait_for(lambda: wrapper.poll() is not None, what="the wrapper to end")
        done = runs.read(state, run["id"])
        assert done["end_reason"] == "stopped" and (done["signal"] == 9 or done["exit_code"] is not None)
        assert not system.process_alive(record["child"]["pid"], record["child"]["start"])
    finally:
        wrapper.kill()
        wrapper.wait()


@pytest.mark.integration
def test_restart_needs_a_known_session_and_leaves_the_agent_alone_without_one(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, "codex")  # Codex's session id comes from its hook: not known yet
    wrapper = start_waiting_agent(state, run["id"])
    try:
        record = wait_for(lambda: (r := runs.read(state, run["id"])) and r["child"] and r["control"] and r,
                          what="start")
        answer = run_control.control(record, "restart", "continue")
        assert answer["ok"] is False and answer["error"] == "session_unknown"
        assert runs.read(state, run["id"])["restarts"] == 0
        assert system.process_alive(record["child"]["pid"], record["child"]["start"])
        assert run_control.control(record, "stop")["ok"]
    finally:
        wrapper.kill()
        wrapper.wait()


@pytest.mark.integration
def test_restart_resumes_the_session_with_the_prompt(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    seen = tmp_path / "seen.json"
    wrapper = start_waiting_agent(state, run["id"], FAKE_AGENT_OUT=str(seen))
    try:
        first = wait_for(lambda: (r := runs.read(state, run["id"])) and r["child"] and r["control"] and r,
                          what="start")
        answer = run_control.control(first, "restart", "keep going")
        assert answer["ok"], answer
        second = runs.read(state, run["id"])
        assert second["restarts"] == 1 and second["status"] == "running"
        assert second["child"]["pid"] != first["child"]["pid"]
        assert not system.process_alive(first["child"]["pid"], first["child"]["start"])
        argv = wait_for(lambda: resumed_argv(seen), what="the resumed agent")
        assert "--settings" in argv  # the restart gets the hooks too
        assert without_hooks(argv) == [
            "--resume", first["session_id"], "--model", "opus", "--effort", "high", "--", "keep going"]
        assert run_control.control(second, "stop")["ok"]
        wait_for(lambda: wrapper.poll() is not None, what="the wrapper to end")
    finally:
        wrapper.kill()
        wrapper.wait()


@pytest.mark.integration
def test_the_agent_commands_of_the_cli(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    env = fake_environment(state)
    shown = subprocess.run([sys.executable, "-m", "swfactory", "agent", "status", run["id"], "--json"], env=env,
                           capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    data = json.loads(shown.stdout)["data"]
    assert data["run"]["id"] == run["id"] and data["liveness"] == "unknown"
    with pytest.raises(FactoryError) as gone:
        run_control.command(state, run["id"], "stop")
    assert gone.value.code == "run_unreachable"


@pytest.mark.integration
def test_a_non_ascii_token_and_a_silent_client_do_not_hurt_the_launcher(tmp_path):
    import json as jsonlib
    import socket

    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    wrapper = start_waiting_agent(state, run["id"])
    try:
        record = wait_for(lambda: (r := runs.read(state, run["id"])) and r["child"] and r["control"] and r,
                          what="start")
        port = record["control"]["port"]
        with socket.create_connection(("127.0.0.1", port), timeout=5) as silent:  # says nothing, holds a thread
            with socket.create_connection(("127.0.0.1", port), timeout=5) as odd:
                odd.sendall((jsonlib.dumps({"token": "ñandú", "command": "stop"}, ensure_ascii=False) + "\n").encode())
                reply = jsonlib.loads(odd.makefile("rb").readline())
            assert reply == {"ok": False, "error": "bad_token"}
            assert run_control.control(record, "status")["ok"]
            assert silent.fileno() != -1
        assert run_control.control(record, "stop")["ok"]
        wait_for(lambda: wrapper.poll() is not None, what="the wrapper to end")
    finally:
        wrapper.kill()
        wrapper.wait()


def test_a_graceful_windows_stop_reaches_only_the_agents_group(monkeypatch):
    """CTRL_BREAK to group 0 would reach every process on the console (the person's shell, a test
    runner): the launcher sends it only to the agent's own group."""
    sent = []

    class Kernel:
        def GenerateConsoleCtrlEvent(self, event, group):  # noqa: N802 - the Windows name
            sent.append((event, group))

    monkeypatch.setattr(launcher.sys, "platform", "win32")
    monkeypatch.setattr(launcher.system, "kernel32", lambda: Kernel())
    launcher.windows_break(4242)
    launcher.windows_break(0)
    assert sent == [(1, 4242)]


@pytest.mark.integration
def test_a_launcher_that_comes_late_cannot_claim_an_abandoned_run(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    runs.put_prompt(state, run["id"], "the prompt")
    runs.abandon(state, run["id"])
    runs.put_prompt(state, run["id"], "the prompt")  # as if the terminal opened after the abandon
    seen = tmp_path / "seen.json"
    done = run_to_end(state, run["id"], FAKE_AGENT_EXIT="0", FAKE_AGENT_OUT=str(seen))
    assert done.returncode != 0 and not seen.exists()  # the agent never ran
    assert "abandoned" in done.stderr + done.stdout
    assert runs.read(state, run["id"])["status"] == "finished"
    assert (state / "runs" / f"{run['id']}.prompt").exists()  # not read by a launcher that was refused


def test_stop_also_stops_a_run_that_starts_while_it_is_abandoned(tmp_path, monkeypatch):
    run = runs.create(tmp_path, {"kind": "task", "id": "CHG-1.1"}, "lead", "claude", "p", str(tmp_path), "t")
    asked = []
    monkeypatch.setattr(run_control.runs, "abandon", lambda root, run_id: None)  # its launcher got there first
    monkeypatch.setattr(run_control.runs, "read", lambda root, run_id, seen=[run]: (
        seen.pop() if seen else {**run, "status": "running"}))
    monkeypatch.setattr(run_control.runs, "liveness", lambda found: "alive")
    monkeypatch.setattr(run_control, "control", lambda found, action: asked.append(action))
    assert run_control.stop(tmp_path, run["id"]) is False and asked == ["stop"]


def test_stop_abandons_a_run_that_has_not_started(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    assert run_control.stop(state, run["id"]) is True
    assert runs.read(state, run["id"])["status"] == "finished"


def setup_hook(tmp_path, body):
    """A setup hook that runs a Python script (the same text works in `sh` and in `cmd.exe`)."""
    file = tmp_path / "setup.py"
    file.write_text(body)
    return {"command": f'"{sys.executable}" "{file}"', "env": {"SWFACTORY_BRANCH": "b1"}, "exit_code": None,
            "at": None}


@pytest.mark.integration
def test_setup_runs_before_the_agent_and_is_recorded(tmp_path):
    state, work = tmp_path / "state", tmp_path / "work"
    work.mkdir()
    marker, seen = tmp_path / "setup-ran", tmp_path / "seen.json"
    hook = setup_hook(tmp_path, f"import os\nopen({str(marker)!r}, 'w').write(os.environ['SWFACTORY_BRANCH'])\n")
    run = make_run(state, work, setup=hook)
    done = run_to_end(state, run["id"], FAKE_AGENT_OUT=str(seen), FAKE_AGENT_EXIT="0")
    assert done.returncode == 0, done.stderr
    assert marker.read_text() == "b1" and seen.exists()  # the hook ran in the run's environment, then the agent
    record = runs.read(state, run["id"])
    assert record["setup"]["exit_code"] == 0 and record["setup"]["at"]
    assert record["end_reason"] == "exited"


@pytest.mark.integration
def test_launches_in_one_workspace_run_setup_once(tmp_path):
    state, work = tmp_path / "state", tmp_path / "work"
    work.mkdir()
    counter = tmp_path / "count"
    body = (f"import time\nopen({str(counter)!r}, 'a').write('x')\ntime.sleep(2)\n")
    runs_ = [make_run(state, work, setup=setup_hook(tmp_path, body)) for _ in range(2)]
    seen = tmp_path / "seen.json"
    env = fake_environment(state, FAKE_AGENT_OUT=str(seen), FAKE_AGENT_EXIT="0")
    children = [subprocess.Popen(agent_command(r["id"]), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True) for r in runs_]
    outputs = [child.communicate(timeout=90)[0] for child in children]
    assert [child.returncode for child in children] == [0, 0], outputs
    assert counter.read_text() == "x"  # the hook ran once
    assert sum("setup already done" in out for out in outputs) == 1
    assert all(runs.read(state, r["id"])["setup"]["exit_code"] == 0 for r in runs_)


@pytest.mark.integration
def test_a_failing_setup_blocks_the_agent_and_says_how_to_retry(tmp_path):
    state, work = tmp_path / "state", tmp_path / "work"
    work.mkdir()
    seen = tmp_path / "seen.json"
    run = make_run(state, work, setup=setup_hook(tmp_path, "import sys\nprint('boom')\nsys.exit(4)\n"))
    done = run_to_end(state, run["id"], FAKE_AGENT_OUT=str(seen))
    assert done.returncode == 4
    assert "boom" in done.stdout and "swfactory task setup CHG-0012-01" in done.stdout
    assert not seen.exists()  # the agent never started
    record = runs.read(state, run["id"])
    assert (record["status"], record["end_reason"], record["setup"]["exit_code"]) == ("finished", "setup_failed", 4)
    assert record["child"] is None


@pytest.mark.integration
def test_the_setup_output_is_masked(tmp_path):
    state, work = tmp_path / "state", tmp_path / "work"
    work.mkdir()
    secret = "ghp_" + "a" * 36
    run = make_run(state, work, setup=setup_hook(tmp_path, f"print('token={secret}')\n"))
    done = run_to_end(state, run["id"], FAKE_AGENT_EXIT="0")
    assert done.returncode == 0 and secret not in done.stdout and "token=" in done.stdout


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == "win32", reason="signals are POSIX")
def test_terminating_the_launcher_ends_a_long_setup(tmp_path):
    import signal

    state, work = tmp_path / "state", tmp_path / "work"
    work.mkdir()
    pidfile = tmp_path / "hook.pid"
    body = f"import os, time\nopen({str(pidfile)!r}, 'w').write(str(os.getpid()))\ntime.sleep(120)\n"
    run = make_run(state, work, setup=setup_hook(tmp_path, body))
    child = subprocess.Popen(agent_command(run["id"]), env=fake_environment(state), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    wait_for(pidfile.exists, what="the setup hook")
    wait_for(lambda: pidfile.read_text(), what="its pid")
    hook_pid = int(pidfile.read_text())
    child.send_signal(signal.SIGTERM)
    child.communicate(timeout=30)

    def gone():
        try:
            os.kill(hook_pid, 0)
        except OSError:
            return True
        return False

    assert wait_for(gone, 15, "the setup hook to end")


@pytest.mark.integration
def test_claude_mcp_reaches_the_launched_agent(tmp_path):
    state, work = tmp_path / "state", tmp_path / "work"
    work.mkdir()
    (work / ".mcp.json").write_text(json.dumps({
        "mcpServers": {"context7": {"command": "echo", "env": {"API_KEY": "secret"}}, "other": {"command": "echo"}}
    }), encoding="utf-8")
    run = runs.create(state, {"kind": "task", "id": "CHG-0012-01"}, "lead", "claude",
                      "do the work", str(work), "t", mcp=["context7"])
    seen = tmp_path / "seen.json"
    wrapper = start_waiting_agent(state, run["id"], FAKE_AGENT_OUT=str(seen))
    try:
        written = wait_for(lambda: seen.exists() and seen.read_text() or None, what="the agent to write argv")
        argv = without_hooks(json.loads(written)["argv"])
        idx = argv.index("--mcp-config")
        assert argv[idx - 1] == "--strict-mcp-config"
        mcp_path = Path(argv[idx + 1])
        assert mcp_path.is_file() and state in mcp_path.parents
        if not system.WINDOWS:
            assert (mcp_path.stat().st_mode & 0o777) == 0o600
        assert json.loads(mcp_path.read_text(encoding="utf-8")) == {
            "mcpServers": {"context7": {"command": "echo", "env": {"API_KEY": "secret"}}}
        }
        record = wait_for(lambda: (r := runs.read(state, run["id"])) and r["control"] and r, what="control")
        assert run_control.control(record, "stop")["ok"]
        wait_for(lambda: wrapper.poll() is not None, what="the wrapper to end")
        assert not mcp_path.exists()
    finally:
        wrapper.kill()
        wrapper.wait()


@pytest.mark.integration
def test_agent_usage_runs_agy_usage_json_and_handles_failures(tmp_path, monkeypatch):
    from swfactory.supervisor import launcher

    script = tmp_path / "fake_agy.py"
    script.write_text(
        "import json, os, sys, time\n"
        "mode = os.environ.get('FAKE_AGY_MODE', 'ok')\n"
        "if mode == 'sleep':\n"
        "    time.sleep(2)\n"
        "elif mode == 'fail':\n"
        "    sys.exit(1)\n"
        "elif mode == 'badjson':\n"
        "    print('not json')\n"
        "else:\n"
        "    print(json.dumps({'argv': sys.argv[1:], 'status': 'SUCCESS'}))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SWFACTORY_ANTIGRAVITY", json.dumps([sys.executable, str(script)]))

    assert launcher.agent_usage("claude") is None
    assert launcher.agent_usage("codex") is None
    assert launcher.agent_usage("antigravity") == {"argv": ["usage", "--json"], "status": "SUCCESS"}

    monkeypatch.setenv("FAKE_AGY_MODE", "fail")
    assert launcher.agent_usage("antigravity") is None

    monkeypatch.setenv("FAKE_AGY_MODE", "badjson")
    assert launcher.agent_usage("antigravity") is None

    monkeypatch.setenv("FAKE_AGY_MODE", "sleep")
    monkeypatch.setattr(launcher, "USAGE_TIMEOUT", 0.1)
    assert launcher.agent_usage("antigravity") is None

    monkeypatch.setenv("SWFACTORY_ANTIGRAVITY", str(tmp_path / "missing-agy"))
    assert launcher.agent_usage("antigravity") is None


@pytest.mark.integration
def test_run_control_loads_without_launcher():
    code = (
        "import sys; import swfactory.app.agents.run_control; "
        "assert 'swfactory.supervisor.launcher' not in sys.modules; "
        "assert 'socketserver' not in sys.modules"
    )
    completed = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_setup_runs_with_the_configured_values_not_the_masked_record(tmp_path, monkeypatch):
    """#569: the run record is masked, so a password in the hook's command or environment reached it as `[redacted]`."""
    from swfactory.supervisor import launcher

    main = tmp_path / "main"
    state = main / ".factory" / "state"
    state.mkdir(parents=True)
    (main / ".factory" / "config.toml").write_text('[workspace]\nsetup = "PGPASSWORD=devpw createdb app"\n')
    url = "postgres://app:devpw@localhost:20000/app"
    seen = {}

    def hook_env(main_, path, branch, cfg, task_id):
        seen["call"] = (main_, branch, task_id)
        return {"DATABASE_URL": url, "SWFACTORY_BRANCH": branch}

    monkeypatch.setattr(launcher.workspaces, "hook_env", hook_env)
    hook = {"command": "PGPASSWORD=[redacted] createdb app", "env": {"DATABASE_URL": "postgres://app:[redacted]@x",
            "SWFACTORY_BRANCH": "b1"}, "exit_code": None, "at": None}
    run = make_run(state, tmp_path, setup=hook)
    command, env = launcher.Supervisor(state, run, 0).fresh_setup(hook)
    assert (command, env["DATABASE_URL"]) == ("PGPASSWORD=devpw createdb app", url)
    assert seen["call"] == (main, "b1", "CHG-0012-01")
    # outside a repository's `.factory/state`, the record is all there is
    other = make_run(tmp_path / "state", tmp_path, setup=hook)
    assert launcher.Supervisor(tmp_path / "state", other, 0).fresh_setup(hook) == (hook["command"], hook["env"])


def test_a_restart_counts_from_the_record_as_it_is_when_it_is_written(tmp_path, monkeypatch):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, session_id="abc")
    supervisor = launcher.Supervisor.__new__(launcher.Supervisor)
    supervisor.root, supervisor.run_id, supervisor.provider, supervisor.cwd = state, run["id"], "claude", str(tmp_path)

    def stop_child() -> None:  # someone else restarted it meanwhile
        runs.update(state, run["id"], lambda r: r.update(restarts=5))

    monkeypatch.setattr(supervisor, "stop_child", stop_child, raising=False)
    for name in ("after_child", "out", "spawn"):
        monkeypatch.setattr(supervisor, name, lambda *a, **k: None, raising=False)
    supervisor.resume(launcher.Request("restart"), "go on")
    assert runs.read(state, run["id"])["restarts"] == 6


def test_finish_records_tokens_from_transcript_and_skips_missing(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from swfactory.app.agents import tokens

    state = tmp_path / "state"
    fixture = Path(__file__).parent / "fixtures" / "telemetry" / "codex-parent.jsonl"
    run = make_run(state, tmp_path, provider="codex")
    runs.update(state, run["id"], lambda r: r.update(transcript_path=str(fixture)))
    sup = launcher.Supervisor(state, runs.read(state, run["id"]), grace=0)
    sup.child = SimpleNamespace(returncode=0)
    sup.finish("exited")
    finished = runs.read(state, run["id"])
    assert finished["tokens"] == tokens.file_tokens("codex", fixture)

    # A missing transcript or OSError/FactoryError must never fail finish
    missing_run = make_run(state, tmp_path, provider="claude")
    runs.update(state, missing_run["id"], lambda r: r.update(transcript_path=str(tmp_path / "missing.jsonl")))
    sup_missing = launcher.Supervisor(state, runs.read(state, missing_run["id"]), grace=0)
    sup_missing.child = SimpleNamespace(returncode=0)
    sup_missing.finish("exited")
    done_missing = runs.read(state, missing_run["id"])
    assert done_missing["status"] == "finished" and "tokens" not in done_missing

    err_run = make_run(state, tmp_path, provider="claude")
    runs.update(state, err_run["id"], lambda r: r.update(transcript_path=str(fixture)))
    monkeypatch.setattr(tokens, "file_tokens", lambda *_a: (_ for _ in ()).throw(OSError("boom")))
    sup_err = launcher.Supervisor(state, runs.read(state, err_run["id"]), grace=0)
    sup_err.child = SimpleNamespace(returncode=0)
    sup_err.finish("exited")
    assert runs.read(state, err_run["id"])["status"] == "finished"


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock probe")
def test_stop_returns_false_for_run_alive_by_lock_when_socket_unreachable(tmp_path, monkeypatch):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    runs.update(state, run["id"], lambda r: r.update(
        status="running",
        wrapper={"pid": 999999, "start": "1", "alive": str(runs.alive_path(state, run["id"]))},
        control={"port": 1, "token": "tok"},
    ))
    monkeypatch.setattr(system, "process_start", lambda pid: None)
    with system.try_lock(runs.alive_path(state, run["id"])) as acquired:
        assert acquired is True
        assert run_control.stop(state, run["id"]) is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock probe")
def test_control_tries_socket_when_alive_by_lock_and_pid_invisible(tmp_path, monkeypatch):
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    runs.update(state, run["id"], lambda r: r.update(
        status="running",
        wrapper={"pid": 999999, "start": "1", "alive": str(runs.alive_path(state, run["id"]))},
        control={"port": 1, "token": "tok"},
    ))
    monkeypatch.setattr(system, "process_start", lambda pid: None)
    attempted = []

    def fake_connect(*_args, **_kwargs):
        attempted.append(True)
        raise OSError("network unreachable")

    monkeypatch.setattr(run_control.socket, "create_connection", fake_connect)
    with system.try_lock(runs.alive_path(state, run["id"])) as acquired:
        assert acquired is True
        with pytest.raises(FactoryError) as exc:
            run_control.control(runs.read(state, run["id"]), "status")
    assert attempted == [True]
    assert exc.value.code == "run_unreachable"
    assert "unreachable from here" in exc.value.message
