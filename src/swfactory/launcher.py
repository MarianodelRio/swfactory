"""`swfactory agent run --run <id>`: supervise one interactive agent in the terminal it was started in.

The only module that runs agent programs (claude, codex). The agent inherits the terminal (no pipes),
so the person talks to it directly; this wrapper only watches it. It records the wrapper and child
processes in the run's record (`runs.py`), serves a small control channel on 127.0.0.1 (one JSON line
per request: `status`, `stop`, `restart`, each with the run's random token) and tells how the agent
ended: it exited, it was stopped, the terminal was closed or the wrapper was killed.

POSIX: the agent is a job of its own in the terminal (its own process group, handed the foreground),
so Ctrl+C and Ctrl+Z reach it and never the wrapper, and a killed agent cannot leave the terminal in
raw mode. Windows (not verified by hand): same console, the wrapper survives Ctrl+C while the agent
gets it, and the agent and its children live in a Job Object that dies with the wrapper.

Raises FactoryError with these codes:
- run_busy (EXIT_CONFLICT): another live wrapper owns the run.
- launch_failed (EXIT_ERROR): the agent program could not be started.
- run_unreachable (EXIT_UNAVAILABLE): the run has no live launcher to talk to.
- control_refused (EXIT_ERROR): the launcher answered no.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import secrets
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from swfactory import agents, runs, system
from swfactory.output import EXIT_CONFLICT, EXIT_ERROR, EXIT_UNAVAILABLE, FactoryError, mask_secrets

GRACE_VARIABLE = "SWFACTORY_STOP_GRACE"  # seconds between asking the agent to stop and killing it
DEFAULT_GRACE = 5.0
POLL_SECONDS = 0.2
CONTINUE_PROMPT = "Continue where you left off."
RESET_SCREEN = "\x1b[?25h\x1b[?1049l\x1b[?2004l"  # show cursor, leave the alternate screen, no bracketed paste
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
COMMANDS = ("status", "stop", "restart")
POSIX = not system.WINDOWS
if POSIX:
    import termios


def grace_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get(GRACE_VARIABLE, DEFAULT_GRACE)))
    except ValueError:
        return DEFAULT_GRACE


def exit_fields(returncode: int) -> dict[str, int | None]:
    """How a child ended: a negative code is a signal (POSIX), anything else an exit code."""
    return {"exit_code": returncode if returncode >= 0 else None, "signal": -returncode if returncode < 0 else None}


def shell_code(run: runs.Run) -> int:
    """The code `swfactory agent run` ends with: the agent's, or 128 + the signal that killed it."""
    if run.get("exit_code") is not None:
        return int(run["exit_code"])
    return 128 + int(run["signal"]) if run.get("signal") else 0


def banner(run: runs.Run) -> str:
    """One line for the person (never the token): what this terminal is running."""
    subject = run["subject"]["id"]
    return f"swfactory · {subject} · {run['role']} · {run['provider']} · {run['id']}"


def title_sequence(title: str) -> str:
    """The escape sequence that names the terminal tab; control characters in `title` are dropped."""
    return f"\x1b]0;{CONTROL_CHARACTERS.sub('', title)}\x07"


def public(run: runs.Run) -> runs.Run:
    """The run without the control token, safe to print."""
    shown = dict(run)
    if shown.get("control"):
        shown["control"] = {key: value for key, value in shown["control"].items() if key != "token"}
    return shown


@dataclass
class Request:
    command: str
    prompt: str | None = None
    done: threading.Event = field(default_factory=threading.Event)
    error: str | None = None


class Supervisor:
    """One launcher process: owns the child, the control server and the run's record."""

    def __init__(self, root: Path, run: runs.Run, grace: float) -> None:
        self.root, self.run_id, self.grace = root, run["id"], grace
        self.provider, self.cwd = run["provider"], run["cwd"]
        self.token = secrets.token_hex(16)
        self.requests: queue.Queue[Request] = queue.Queue()
        self.child: subprocess.Popen[bytes] | None = None
        self.hangup, self.terminated = threading.Event(), threading.Event()
        self.finished, self.enter = threading.Event(), threading.Event()
        self.interactive = os.isatty(0) and os.isatty(1)
        self.session: str | None = None
        self.saved_tty: Any = None
        self.job: Any = None
        self.port = 0
        self.waiting = False
        self.console_handler: Any = None

    # ---- record
    def patch(self, **fields: Any) -> runs.Run:
        def apply(run: runs.Run) -> None:
            run.update(fields)

        return runs.update(self.root, self.run_id, apply)

    def out(self, text: str) -> None:
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError):  # the terminal is already gone
            pass

    # ---- control channel
    def serve(self) -> None:
        supervisor = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                self.wfile.write((json.dumps(supervisor.answer(self.rfile.readline(65536))) + "\n").encode())

        socketserver.ThreadingTCPServer.allow_reuse_address = True
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        self.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def answer(self, line: bytes) -> dict[str, Any]:
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not secrets.compare_digest(
                    str(request.get("token", "")), self.token):
                return {"ok": False, "error": "bad_token"}
            command = request.get("command")
            if command == "status":
                return {"ok": True, "run": public(runs.read(self.root, self.run_id) or {})}
            if command not in COMMANDS:
                return {"ok": False, "error": f"unknown command '{command}'"}
            ask = Request(command, request.get("prompt") if isinstance(request.get("prompt"), str) else None)
            self.requests.put(ask)
            ask.done.wait(self.grace + 30)
            return {"ok": ask.done.is_set() and ask.error is None, "error": ask.error,
                    "run": public(runs.read(self.root, self.run_id) or {})}
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ---- the child
    def environment(self) -> dict[str, str]:
        return {**os.environ, runs.RUN_VARIABLE: self.run_id, runs.STATE_VARIABLE: str(self.root)}

    def spawn(self, argv: list[str]) -> None:
        try:
            system.check_batch_arguments(argv, argv[1:])
            options: dict[str, Any] = {"cwd": self.cwd, "env": self.environment()}
            if POSIX:
                self.saved_tty = None
                with contextlib.suppress(termios.error, OSError):
                    self.saved_tty = termios.tcgetattr(0)
                # A job of its own: killable as a whole, and it can own the terminal. The signals
                # the wrapper ignores are ignored by whatever it starts, so restore them first.
                options["process_group"] = 0
                for number in (signal.SIGTTOU, signal.SIGTSTP):
                    signal.signal(number, signal.SIG_DFL)
            self.child = subprocess.Popen(argv, **options)  # no pipes: the agent owns the terminal
        except (OSError, FactoryError) as exc:
            raise FactoryError("launch_failed", f"cannot start the agent: {exc}", EXIT_ERROR) from exc
        finally:
            if POSIX:
                signal.signal(signal.SIGTTOU, signal.SIG_IGN)  # so the wrapper may hand the terminal over
                signal.signal(signal.SIGTSTP, signal.SIG_IGN)
        if POSIX:
            self.give_terminal(self.child.pid)
        else:
            self.job = windows_job(self.child)
        run = self.patch(status="running", child={"pid": self.child.pid, "start": system.process_start(
            self.child.pid)}, ended_at=None, end_reason=None, exit_code=None, signal=None)
        if run["started_at"] is None:
            self.patch(started_at=runs.now())

    def give_terminal(self, group: int) -> None:
        if self.interactive:
            with contextlib.suppress(OSError):
                os.tcsetpgrp(0, group)

    def running(self) -> bool:
        return self.child is not None and self.child.poll() is None

    def stop_child(self) -> None:
        """Ask the agent to stop, kill it (and everything it started) if it takes longer than the grace."""
        if self.child is None:
            return
        if self.child.poll() is None:
            self.signal_child(graceful=True)
            try:
                self.child.wait(self.grace)
            except subprocess.TimeoutExpired:
                self.signal_child(graceful=False)
                self.child.wait()
        self.signal_child(graceful=False)  # grandchildren that outlived their parent

    def signal_child(self, graceful: bool) -> None:
        assert self.child is not None
        if graceful and POSIX:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.child.pid, signal.SIGTERM)
        elif graceful:
            windows_break()
        elif POSIX:
            system.kill_tree(self.child)
        else:
            windows_terminate(self.job, self.child)

    def after_child(self) -> None:
        """The agent is gone: take the terminal back and leave it usable."""
        assert self.child is not None
        if POSIX:
            self.give_terminal(os.getpgrp())
            if self.saved_tty is not None:
                with contextlib.suppress(termios.error, OSError):
                    termios.tcsetattr(0, termios.TCSANOW, self.saved_tty)
            if self.interactive:
                self.out(RESET_SCREEN)

    def finish(self, reason: str) -> None:
        assert self.child is not None
        run = runs.read(self.root, self.run_id) or {}
        state = run.get("agent_state")
        self.patch(status="finished", ended_at=runs.now(), end_reason=reason, **exit_fields(self.child.returncode),
                   agent_state=state if state == "error" else "ended")

    def terminal_alive(self) -> bool:
        if not (POSIX and self.interactive):
            return True
        try:
            os.tcgetpgrp(0)
            return True
        except OSError:  # EIO / ENOTTY after a hangup
            return False

    # ---- requests
    def restart(self, ask: Request) -> None:
        run = runs.read(self.root, self.run_id) or {}
        try:
            argv = agents.resume_argv(self.provider, run.get("session_id"), ask.prompt or CONTINUE_PROMPT,
                                      run.get("model"), run.get("effort"), self.cwd)
        except FactoryError as exc:
            ask.error = exc.code
            return
        self.stop_child()
        self.after_child()
        self.patch(restarts=int(run.get("restarts") or 0) + 1)
        self.waiting = False
        self.out(f"\r\n[swfactory] restarting {run['id']}\r\n")
        try:
            self.spawn(argv)
        except FactoryError as exc:
            ask.error = exc.code
            self.patch(error=mask_secrets(exc.message))

    def loop(self) -> str:
        """Watch the agent until it ends and the wrapper has nothing left to do; why it ended."""
        reason = "exited"
        while True:
            try:
                ask: Request | None = self.requests.get(timeout=POLL_SECONDS)
            except queue.Empty:
                ask = None
            if self.terminated.is_set() or self.hangup.is_set() or not self.terminal_alive():
                reason = "wrapper_terminated" if self.terminated.is_set() and not self.hangup.is_set() \
                    else "terminal_closed"
                self.stop_child()
                self.after_child()
                self.finish(reason)
                return reason
            if ask is not None and ask.command == "stop":
                reason = "stopped" if self.running() else "exited"
                if not self.waiting:  # a stop after the agent ended on its own leaves that end as it is
                    self.stop_child()
                    self.after_child()
                    self.finish(reason)
                ask.done.set()  # only now: the final state is on disk
                return reason
            if ask is not None:
                self.restart(ask)
                ask.done.set()
                continue
            if self.running() or self.waiting:
                if self.waiting and self.enter.is_set():
                    return reason
                continue
            self.stop_child()
            self.after_child()
            self.finish("exited")
            if not self.interactive:
                return "exited"
            self.waiting = True
            code = shell_code(runs.read(self.root, self.run_id) or {})
            self.out(f"\r\nagent ended (exit {code}) — press Enter to close\r\n")
            threading.Thread(target=self.wait_for_enter, daemon=True).start()

    def wait_for_enter(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            sys.stdin.readline()
        self.enter.set()

    # ---- life of the wrapper
    def install_signals(self) -> None:
        if POSIX:
            signal.signal(signal.SIGINT, lambda *_: None)  # Ctrl+C is for the agent, never for the wrapper
            signal.signal(signal.SIGHUP, lambda *_: self.hangup.set())
            signal.signal(signal.SIGTERM, lambda *_: self.terminated.set())
        else:
            signal.signal(signal.SIGINT, lambda *_: None)
            install_console_handler(self)

    def run(self, first_argv: list[str], run: runs.Run) -> int:
        self.install_signals()
        self.serve()
        wrapper = {"pid": os.getpid(), "start": system.process_start(os.getpid())}

        def claim(current: runs.Run) -> None:
            if runs.liveness(current) == "alive" and (current["wrapper"] or {}).get("pid") != os.getpid():
                raise FactoryError("run_busy", f"{current['id']} is already supervised by another launcher",
                                   EXIT_CONFLICT, next=f"swfactory agent status {current['id']}")
            current.update(status="starting", wrapper=wrapper, child=None, control={"port": self.port,
                           "token": self.token}, ended_at=None, end_reason=None, exit_code=None, signal=None,
                           error=None, session_id=self.session)

        runs.update(self.root, self.run_id, claim)
        if sys.stdout.isatty():
            self.out(title_sequence(run["title"]))
        self.out(banner(run) + "\n")
        try:
            self.spawn(first_argv)
        except FactoryError as exc:
            self.patch(status="finished", ended_at=runs.now(), end_reason="launch_failed", control=None,
                       error=mask_secrets(exc.message))
            raise
        try:
            self.loop()
        finally:
            self.finished.set()
            self.patch(control=None)
        return shell_code(runs.read(self.root, self.run_id) or {})


def run_agent(root: Path, run_id: str) -> int:
    """Supervise the run `run_id` in this terminal; the exit code to end with."""
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", 3, next="swfactory agent status <run>")
    supervisor = Supervisor(root, run, grace_seconds())
    if run["provider"] == "claude":  # Claude takes the session id we choose; Codex tells its own later
        supervisor.session = str(uuid.uuid4())
    argv = agents.launch_argv(run["provider"], run["prompt"], run["model"], run["effort"], supervisor.session)
    return supervisor.run(argv, run)


# ---- the client side

def control(run: runs.Run, command: str, prompt: str | None = None, timeout: float = 10.0) -> dict[str, Any]:
    """Send `command` ("status", "stop", "restart") to the launcher of `run` and return its answer
    ({"ok", "error", "run"}). The record must hold the control token (read it with `runs.read`)."""
    info, wrapper = run.get("control") or {}, run.get("wrapper") or {}
    unreachable = FactoryError("run_unreachable", f"{run['id']} has no live launcher to talk to",
                               EXIT_UNAVAILABLE, next=f"swfactory agent status {run['id']}")
    if not info.get("port") or (wrapper.get("pid") and not system.process_alive(wrapper["pid"], wrapper.get("start"))):
        raise unreachable
    request = json.dumps({"token": info.get("token", ""), "command": command, "prompt": prompt}) + "\n"
    try:
        with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=timeout) as connection:
            connection.settimeout(timeout)
            connection.sendall(request.encode())
            line = connection.makefile("rb").readline(1 << 20)
        answer: dict[str, Any] = json.loads(line)
    except (OSError, ValueError) as exc:
        raise unreachable from exc
    return answer


def command(root: Path, run_id: str, name: str, prompt: str | None = None) -> dict[str, Any]:
    """`control` for the CLI: the answer's run (without the token), or the refusal as an error."""
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", 3, next="swfactory agent status <run>")
    answer = control(run, name, prompt)
    if not answer.get("ok"):
        raise FactoryError("control_refused", f"{run_id}: {answer.get('error') or 'refused'}", EXIT_ERROR)
    return {"run": answer["run"]}


def status(root: Path, run_id: str) -> dict[str, Any]:
    """The run's record (without the token) and its liveness, read from the file."""
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", 3, next="swfactory agent status <run>")
    return {"run": public(run), "liveness": runs.liveness(run)}


# ---- Windows: kept small and apart; each function is a no-op elsewhere

def windows_job(child: subprocess.Popen[bytes]) -> Any:
    """A Job Object holding the agent, killed when the wrapper goes away. None if Windows refuses."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        return None
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    kernel.AssignProcessToJobObject(job, int(child._handle))  # the handle Popen keeps for the process
    return job


def windows_break() -> None:
    """Ask the processes on this console to stop (CTRL_BREAK); the wrapper's own handler ignores it."""
    if sys.platform == "win32":
        import ctypes

        ctypes.WinDLL("kernel32").GenerateConsoleCtrlEvent(1, 0)


def windows_terminate(job: Any, child: subprocess.Popen[bytes]) -> None:
    """Kill the agent and everything in its job; without a job, the tree by `taskkill`."""
    if sys.platform != "win32":
        return
    if job:
        import ctypes

        ctypes.WinDLL("kernel32").TerminateJobObject(job, 1)
    system.kill_tree(child)


def install_console_handler(supervisor: Supervisor) -> None:
    """Windows: Ctrl+C and Ctrl+Break never end the wrapper; closing the console records it and stops
    the agent before Windows ends the wrapper."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    def handler(event: int) -> bool:
        if event in (0, 1):  # CTRL_C, CTRL_BREAK: the agent gets them, we go on
            return True
        supervisor.hangup.set()  # CTRL_CLOSE, CTRL_LOGOFF, CTRL_SHUTDOWN
        supervisor.finished.wait(supervisor.grace + 3)
        return True

    routine = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)(handler)
    supervisor.console_handler = routine  # keep it alive: Windows only holds a pointer
    ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(routine, True)
