"""Helpers for the launcher tests: runs wired to the fake agent, and `swfactory` as a child process."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from swfactory.store import runs

FAKE_AGENT = Path(__file__).parent / "fakes" / "agent"


def fake_environment(state: Path, **extra: str) -> dict[str, str]:
    """An environment where every agent is the fake one and stopping takes one second at most."""
    program = json.dumps([sys.executable, str(FAKE_AGENT)])
    return {**os.environ, "SWFACTORY_CLAUDE": program, "SWFACTORY_CODEX": program,
            "SWFACTORY_ANTIGRAVITY": program, "SWFACTORY_GROK": program, "SWFACTORY_STATE": str(state),
            "SWFACTORY_STOP_GRACE": "1", "PYTHONIOENCODING": "utf-8", **extra}


def make_run(state: Path, cwd: Path, provider: str = "claude", **fields: Any) -> dict[str, Any]:
    run = runs.create(state, {"kind": "task", "id": "CHG-0012-01"}, "lead", provider, "do the work", str(cwd),
                      "12.1 · lead", "opus", "high")
    return runs.update(state, run["id"], lambda r: r.update(fields)) if fields else run


def agent_command(run_id: str) -> list[str]:
    return [sys.executable, "-m", "swfactory", "agent", "run", "--run", run_id]


def start_waiting_agent(state: Path, run_id: str, **env: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(agent_command(run_id), env=fake_environment(state, **env), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def resumed_argv(seen: Path) -> list[str] | None:
    """The arguments of the resumed agent; None while it has not written them whole."""
    try:
        argv = json.loads(seen.read_text(encoding="utf-8"))["argv"]
    except (OSError, ValueError):
        return None
    return argv if argv[:1] == ["--resume"] else None


def run_to_end(state: Path, run_id: str, timeout: float = 60, **env: str) -> subprocess.CompletedProcess[str]:
    """`swfactory agent run` without a terminal, until it ends."""
    return subprocess.run(agent_command(run_id), env=fake_environment(state, **env), capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout, stdin=subprocess.DEVNULL)


def wait_for(condition: Callable[[], Any], timeout: float = 30, what: str = "the condition") -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if value := condition():
            return value
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def wait_for_status(state: Path, run_id: str, status: str, timeout: float = 30) -> dict[str, Any]:
    return wait_for(lambda: (r := runs.read(state, run_id)) and r["status"] == status and r, timeout,
                    f"{run_id} to be {status}")


def set_liveness(state: Path, run_id: str, liveness: str) -> dict[str, Any]:
    """Put the run's record in the state that `runs.liveness` reads as `liveness` ("alive" with this
    process as its wrapper, "finished", or "unknown": created and never started)."""
    from swfactory.core import system

    def apply(run: dict[str, Any]) -> None:
        if liveness == "alive":
            run.update(status="running", wrapper={"pid": os.getpid(), "start": system.process_start(os.getpid())})
        elif liveness == "finished":
            run.update(status="finished", ended_at=runs.now(), end_reason="terminal_closed")
        else:
            run.update(status="created", wrapper=None)

    return runs.update(state, run_id, apply)


class FakeLauncher:
    """The control channel of a launcher, answering `ok` to every command and remembering them:
    `with FakeLauncher(state, run_id) as launcher: ...` then `launcher.requests`. The run is alive
    (this process is its wrapper). `stop` ends the run in its record, as the real launcher does; with
    `refuse_stop` it answers ok but leaves the run alive, with `answer_no` it refuses everything."""

    def __init__(self, state: Path, run_id: str, refuse_stop: bool = False, answer_no: bool = False) -> None:
        import socket
        import threading

        self.state, self.run_id, self.refuse_stop, self.answer_no = state, run_id, refuse_stop, answer_no
        self.requests: list[dict[str, Any]] = []
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.thread = threading.Thread(target=self.serve, daemon=True)

    def serve(self) -> None:
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                request = json.loads(connection.makefile("rb").readline())
                self.requests.append(request)
                if request["command"] == "stop" and not self.refuse_stop:
                    set_liveness(self.state, self.run_id, "finished")
                answer = {"ok": not self.answer_no, "error": "no" if self.answer_no else None,
                          "run": {"id": self.run_id}}
                connection.sendall((json.dumps(answer) + "\n").encode())

    def __enter__(self) -> FakeLauncher:
        set_liveness(self.state, self.run_id, "alive")
        runs.update(self.state, self.run_id, lambda r: r.update(
            control={"port": self.server.getsockname()[1], "token": "t"}))
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.close()


def without_hooks(argv: list[str]) -> list[str]:
    """`argv` of a fake agent without the hook settings the launcher adds (`--settings <json>` for Claude,
    `--dangerously-bypass-hook-trust` and `-c hooks.*` for Codex)."""
    kept, skip = [], False
    for index, arg in enumerate(argv):
        if skip:
            skip = False
        elif arg in ("--settings", "--add-dir") or (arg == "-c" and argv[index + 1].startswith("hooks.")):
            skip = True
        elif arg != "--dangerously-bypass-hook-trust":
            kept.append(arg)
    return kept
