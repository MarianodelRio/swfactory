"""The launcher in a real pseudo-terminal: the agent owns the terminal, Ctrl+C reaches it and not the
wrapper, and closing the terminal ends it. POSIX only: Windows has no pty."""

import json
import os
import select
import signal
import subprocess
import sys
import time

import pytest
from launcher_support import fake_environment, make_run, wait_for, wait_for_status

from swfactory.app.agents import run_control
from swfactory.core import system
from swfactory.store import runs

pty = pytest.importorskip("pty", reason="needs a POSIX pseudo-terminal")
pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs a POSIX pseudo-terminal")


class Terminal:
    """`swfactory agent run` on the slave side of a pty; the test is the person at the keyboard."""

    def __init__(self, state, run_id, **env):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:  # pragma: no cover - the child process
            os.execvpe(sys.executable, [sys.executable, "-m", "swfactory", "agent", "run", "--run", run_id],
                       fake_environment(state, **env))
        self.screen = ""
        self.closed = False

    def read(self, until=None, timeout=15.0):
        """Everything printed so far, waiting for `until` to appear (or `timeout`)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if until and until in self.screen:
                break
            ready, _, _ = select.select([self.fd], [], [], 0.1)
            if ready:
                try:
                    data = os.read(self.fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                self.screen += data.decode("utf-8", "replace")
            elif until is None and time.monotonic() > end - timeout + 0.3:
                break
        return self.screen

    def type(self, data):
        os.write(self.fd, data)

    def close(self):
        if not self.closed:
            self.closed = True
            os.close(self.fd)

    def exit_code(self, timeout=15.0):
        """How the wrapper ended: its exit code, or 128 + the signal."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            done, status = os.waitpid(self.pid, os.WNOHANG)
            if done:
                return os.waitstatus_to_exitcode(status)
            time.sleep(0.05)
        os.kill(self.pid, signal.SIGKILL)
        os.waitpid(self.pid, 0)
        raise AssertionError("the wrapper did not end")

    def reap(self):
        for call in (lambda: os.kill(self.pid, signal.SIGKILL), lambda: os.waitpid(self.pid, 0)):
            try:
                call()
            except (ProcessLookupError, ChildProcessError):
                pass
        self.close()


@pytest.fixture
def terminal(tmp_path):
    opened = []

    def open_terminal(provider="claude", **env):
        state = tmp_path / "state"
        run = make_run(state, tmp_path, provider)
        term = Terminal(state, run["id"], **env)
        opened.append(term)
        record = wait_for(lambda: (r := runs.read(state, run["id"])) and r["status"] == "running" and r["child"] and r,
                          what="the agent to start")
        return term, state, run["id"], record

    yield open_terminal
    for term in opened:
        term.reap()


def test_the_agent_owns_the_terminal_and_ctrl_c_goes_to_it_not_to_the_wrapper(terminal):
    term, state, run_id, record = terminal(FAKE_AGENT_COOKED="1")
    screen = term.read("FAKE start")
    assert "fg=True" in screen and "CHG-0012-01 · lead · claude" in screen
    term.type(b"\x03")  # line mode: the terminal turns it into SIGINT for the foreground group
    assert "FAKE got SIGINT #1" in term.read("FAKE got SIGINT #1")
    assert system.process_alive(record["wrapper"]["pid"], record["wrapper"]["start"])
    assert runs.read(state, run_id)["status"] == "running"


def test_keys_and_a_raw_ctrl_c_reach_the_agent(terminal):
    term, state, run_id, record = terminal()
    term.read("FAKE start")
    term.type(b"a")
    assert "FAKE key b'a'" in term.read("FAKE key b'a'")
    term.type(b"\x03")  # raw mode: just a byte for the agent to read
    assert "FAKE key b'\\x03'" in term.read("FAKE key b'\\x03'")
    assert system.process_alive(record["wrapper"]["pid"], record["wrapper"]["start"])


def test_the_title_and_banner_reach_the_terminal(terminal):
    term, *_ = terminal()
    screen = term.read("FAKE start")
    assert "\x1b]0;12.1 · lead\x07" in screen


def test_the_agent_ends_by_itself(terminal):
    term, state, run_id, record = terminal()
    term.read("FAKE start")
    term.type(b"q")
    assert "press Enter to close" in term.read("press Enter to close")
    done = wait_for_status(state, run_id, "finished")
    assert (done["end_reason"], done["exit_code"], done["signal"]) == ("exited", 7, None)
    assert runs.liveness(done) == "finished"  # the wrapper still waits for Enter, but the run is over
    term.type(b"\x03")  # Ctrl+C while the wrapper waits: it is not the way out
    time.sleep(0.5)
    assert system.process_alive(record["wrapper"]["pid"], record["wrapper"]["start"])
    term.type(b"\n")
    assert term.exit_code() == 7


def test_stop_asks_the_agent_and_the_whole_group_goes(terminal, tmp_path):
    grandchild = tmp_path / "grandchild"
    term, state, run_id, record = terminal(FAKE_AGENT_GRANDCHILD=str(grandchild))
    wait_for(lambda: grandchild.exists() and grandchild.read_text(), what="the grandchild")  # written, not just created
    pid = int(grandchild.read_text())
    assert run_control.control(runs.read(state, run_id), "stop")["ok"]
    done = runs.read(state, run_id)
    assert (done["status"], done["end_reason"], done["exit_code"]) == ("finished", "stopped", 143)
    assert term.exit_code() == 143
    wait_for(lambda: subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode != 0,
             what="the grandchild to die")


def test_stop_kills_an_agent_that_ignores_it_after_the_grace(terminal):
    term, state, run_id, record = terminal(FAKE_AGENT_STUBBORN="1")
    term.read("FAKE start")
    started = time.monotonic()
    assert run_control.control(runs.read(state, run_id), "stop")["ok"]
    took = time.monotonic() - started
    done = runs.read(state, run_id)
    assert done["signal"] == signal.SIGKILL and done["end_reason"] == "stopped"
    assert 0.9 < took < 10  # the grace is one second in these tests
    assert not system.process_alive(record["child"]["pid"], record["child"]["start"])
    assert term.exit_code() == 137


def test_restart_resumes_in_the_same_terminal(terminal):
    term, state, run_id, record = terminal()
    term.read("FAKE start")
    answer = run_control.control(runs.read(state, run_id), "restart", "keep going")
    assert answer["ok"], answer
    screen = term.read("--resume")
    assert f'"--resume", "{record["session_id"]}"' in screen and "keep going" in screen
    done = runs.read(state, run_id)
    assert done["restarts"] == 1 and done["child"]["pid"] != record["child"]["pid"]
    assert not system.process_alive(record["child"]["pid"], record["child"]["start"])
    term.type(b"b")  # the new agent has the keyboard
    assert "FAKE key b'b'" in term.read("FAKE key b'b'")
    assert run_control.control(runs.read(state, run_id), "stop")["ok"]


def test_an_agent_that_ended_can_be_resumed_from_the_same_wrapper(terminal):
    term, state, run_id, record = terminal()
    term.read("FAKE start")
    term.type(b"q")
    term.read("press Enter to close")
    wait_for_status(state, run_id, "finished")
    assert run_control.control(runs.read(state, run_id), "restart", "again")["ok"]
    running = runs.read(state, run_id)
    assert running["status"] == "running" and running["end_reason"] is None and running["restarts"] == 1
    assert run_control.control(running, "stop")["ok"]


def test_a_resumed_agent_gets_every_key_and_the_wrapper_waits_again_when_it_ends(terminal):
    term, state, run_id, record = terminal()
    term.read("FAKE start")
    term.type(b"q")
    term.read("press Enter to close")
    wait_for_status(state, run_id, "finished")
    assert run_control.control(runs.read(state, run_id), "restart", "again")["ok"]
    term.read('"again"')
    for key in b"abcdefgh":
        term.type(bytes([key]))
    assert "FAKE key b'h'" in term.read("FAKE key b'h'")
    assert all(f"FAKE key b'{c}'" in term.screen for c in "abcdefgh")  # none went to a stale reader
    term.type(b"q")
    wait_for(lambda: term.read(timeout=0.3).count("press Enter to close") == 2, what="the wrapper to wait again")
    done = wait_for_status(state, run_id, "finished")
    assert (done["end_reason"], done["exit_code"], done["restarts"]) == ("exited", 7, 1)
    term.type(b"\n")
    assert term.exit_code() == 7


def test_closing_the_terminal_while_waiting_for_enter_keeps_how_it_ended(terminal):
    term, state, run_id, record = terminal()
    term.read("FAKE start")
    term.type(b"q")
    term.read("press Enter to close")
    wait_for_status(state, run_id, "finished")
    term.close()
    term.exit_code()
    assert runs.read(state, run_id)["end_reason"] == "exited"


def test_closing_the_terminal_ends_the_agent(terminal):
    term, state, run_id, record = terminal()
    term.read("FAKE start")
    term.close()
    done = wait_for_status(state, run_id, "finished")
    assert done["end_reason"] == "terminal_closed"
    wait_for(lambda: not system.process_alive(record["child"]["pid"], record["child"]["start"]), what="the agent")
    term.exit_code()  # the wrapper ended too


def test_killing_the_wrapper_stops_the_agent(terminal):
    term, state, run_id, record = terminal()
    term.read("FAKE start")
    os.kill(record["wrapper"]["pid"], signal.SIGTERM)
    done = wait_for_status(state, run_id, "finished")
    assert done["end_reason"] == "wrapper_terminated"
    assert not system.process_alive(record["child"]["pid"], record["child"]["start"])


def test_ctrl_z_does_not_freeze_the_terminal(terminal, tmp_path):
    agent = tmp_path / "agent.py"
    agent.write_text("import time\nprint('UP', flush=True)\ntime.sleep(1.5)\nprint('DONE', flush=True)\n")
    term, *_ = terminal(SWFACTORY_CLAUDE=json.dumps([sys.executable, str(agent)]))
    term.read("UP")
    term.type(b"\x1a")
    screen = term.read("DONE", timeout=8)
    assert "DONE" in screen


@pytest.mark.integration
def test_ctrl_c_ends_a_hung_setup(tmp_path):
    state = tmp_path / "state"
    setup = {"command": "echo HOOK; sleep 30", "env": {}, "exit_code": None, "at": None}
    run = make_run(state, tmp_path, setup=setup)
    term = Terminal(state, run["id"])
    try:
        term.read("HOOK\r\n")
        time.sleep(0.5)
        term.type(b"\x03")
        screen = term.read("setup failed", timeout=8)
        assert "setup failed" in screen
        assert wait_for_status(state, run["id"], "finished")["end_reason"] == "setup_failed"
    finally:
        term.reap()
