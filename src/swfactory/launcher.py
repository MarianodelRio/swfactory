"""`swfactory agent run --run <id>`: supervise one interactive agent in the terminal it was started in.

The only module that starts agent sessions (claude, codex, agy). The agent inherits the terminal (no pipes),
so the person talks to it directly; this wrapper only watches it. It records the wrapper and child
processes in the run's record (`runs.py`), serves a small control channel on 127.0.0.1 (one JSON line
per request: `status`, `stop`, `restart`, `reply`, each with the run's random token) and tells how the agent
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
- `reply` (the person's text to a lead or designer that asks or is idle; see `reply`): usage_error,
  role_not_replyable, agent_busy, needs_terminal, reply_stale, session_unknown, reply_unsafe (EXIT_CONFLICT or
  EXIT_PRECONDITION), reply_unsupported (a launcher that started before this existed).
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import secrets
import select
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from swfactory import agents, records, runs, system, workspaces
from swfactory.adapters import agents as agent_providers
from swfactory.output import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_PRECONDITION,
    EXIT_UNAVAILABLE,
    EXIT_USAGE,
    FactoryError,
    mask_secrets,
)

GRACE_VARIABLE = "SWFACTORY_STOP_GRACE"  # seconds between asking the agent to stop and killing it
DEFAULT_GRACE = 5.0
POLL_SECONDS = 0.2
REVIEW_LOOK_SECONDS = 1.0  # how often a reviewer's launcher asks whether its review is over
USAGE_TIMEOUT = 5.0  # seconds to wait for `agy usage --json`
CONTINUE_PROMPT = "Continue where you left off."
RESET_SCREEN = "\x1b[?25h\x1b[?1049l\x1b[?2004l"  # show cursor, leave the alternate screen, no bracketed paste
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
COMMANDS = ("status", "stop", "restart", "reply")
REPLY_ROLES = ("lead", "designer")  # whose questions the person answers
REPLY_KINDS = ("answer", "changes", "note")
REPLY_LIMIT = 4000  # characters of one reply
REPLY_BUSY = ("working", "starting", None)  # the agent is on it (or about to be): ask again when it stops
REPLY_TERMINAL = ("waiting", "limited", "error", "ended")  # nothing a text can fix: the terminal, or Resume
REPLY_EXIT = {"agent_busy": EXIT_CONFLICT, "reply_stale": EXIT_CONFLICT, "role_not_replyable": EXIT_PRECONDITION,
              "needs_terminal": EXIT_PRECONDITION, "session_unknown": EXIT_PRECONDITION,
              "reply_unsafe": EXIT_PRECONDITION}
if sys.platform != "win32":
    import termios


def _hook_settings(provider: str, root: Path, cwd: str) -> agents.Settings:
    program = agents.swfactory_program()
    agent_providers.get(provider).prepare_launch(root, program, system.WINDOWS)
    return agents.hook_settings(provider, program, state=root, cwd=cwd)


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
    if (exit_code := run.get("exit_code")) is not None:
        return int(exit_code)
    return 128 + int(sig) if (sig := run.get("signal")) else 0


def banner(run: runs.Run) -> str:
    """One line for the person (never the token): what this terminal is running."""
    subject = run["subject"]["id"]
    return f"swfactory · {subject} · {run['role']} · {run['provider']} · {run['id']}"


def title_sequence(title: str) -> str:
    """The escape sequence that names the terminal tab; control characters in `title` are dropped."""
    return f"\x1b]0;{CONTROL_CHARACTERS.sub('', title)}\x07"


def public(run: runs.Run) -> runs.Run:
    """The run without the control token, safe to print."""
    shown = cast(runs.Run, dict(run))
    if control := shown.get("control"):
        shown["control"] = cast(records.RunControl, {key: value for key, value in control.items() if key != "token"})
    return shown


@dataclass
class Request:
    command: str
    prompt: str | None = None
    kind: records.RunReplyKind = "answer"  # of a `reply`: what the text is
    by: records.RunReplyBy = "cli"  # of a `reply`: who sent it (`board` or `cli`)
    expect: str | None = None  # of a `reply`: the `last_event_at` the sender saw; another one means it moved on
    done: threading.Event = field(default_factory=threading.Event)
    error: str | None = None


REPLY_SECONDS = 5.0  # how long an ending wrapper waits for its last control answers


class Supervisor:
    """One launcher process: owns the child, the control server and the run's record."""

    def __init__(self, root: Path, run: runs.Run, grace: float,
                 supervise_review: Callable[[Path, runs.Run, bool], bool] | None = None) -> None:
        self.root, self.run_id, self.grace = root, run["id"], grace
        self.supervise_review = supervise_review
        self.provider, self.cwd = run["provider"], run["cwd"]
        self.reviewer = run["role"] == "reviewer"
        self.review_look = 0.0
        self.token = secrets.token_hex(16)
        self.requests: queue.Queue[Request] = queue.Queue()
        self.child: subprocess.Popen[bytes] | None = None
        self.hangup, self.terminated = threading.Event(), threading.Event()
        self.finished = threading.Event()
        self.interactive = system.is_terminal(0) and system.is_terminal(1)
        self.session: str | None = None
        self.saved_tty: Any = None
        self.job: Any = None
        self.port = 0
        self.ended = False  # the run is recorded as finished and nothing runs; the wrapper may wait for Enter
        self.reason = "exited"
        self.leftovers_done = False
        self.closing = False
        self.console_handler: Any = None
        self.replying = 0  # control answers being written; the wrapper waits for them before it exits
        self.replies = threading.Condition()

    # ---- record
    def patch(self, **fields: Any) -> runs.Run:
        return runs.update(self.root, self.run_id, lambda run: cast(dict[str, Any], run).update(fields))

    def out(self, text: str) -> None:
        try:
            sys.stdout.write(mask_secrets(text))
            sys.stdout.flush()
        except (OSError, ValueError):  # the terminal is already gone
            pass

    # ---- control channel
    def serve(self) -> None:
        supervisor = self

        class Handler(socketserver.StreamRequestHandler):
            timeout = 10  # a client that says nothing must not hold a thread for ever

            def handle(self) -> None:
                with supervisor.replies:
                    supervisor.replying += 1
                try:
                    try:
                        reply = supervisor.answer(self.rfile.readline(65536))
                    except Exception as exc:  # noqa: BLE001 - whatever a client sends, it gets an answer
                        reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                    with contextlib.suppress(OSError):
                        self.wfile.write((json.dumps(reply) + "\n").encode())
                        self.wfile.flush()
                finally:
                    with supervisor.replies:
                        supervisor.replying -= 1
                        supervisor.replies.notify_all()

        socketserver.ThreadingTCPServer.allow_reuse_address = True
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        self.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def answer(self, line: bytes) -> dict[str, Any]:
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not secrets.compare_digest(
                    str(request.get("token", "")).encode(), self.token.encode()):
                return {"ok": False, "error": "bad_token"}
            command = request.get("command")
            if command == "status":
                return {"ok": True, "run": public(cast(runs.Run, runs.read(self.root, self.run_id) or {}))}
            if command not in COMMANDS:
                return {"ok": False, "error": f"unknown command '{command}'"}
            ask = Request(command, request.get("prompt") if isinstance(request.get("prompt"), str) else None)
            if command == "reply":
                expect = request.get("expect")
                event_at = expect.get("event_at") if isinstance(expect, dict) else None
                raw_kind, raw_by = request.get("kind"), request.get("by")
                ask.kind = cast(records.RunReplyKind, raw_kind) if raw_kind in REPLY_KINDS else "answer"
                ask.by = cast(records.RunReplyBy, raw_by) if raw_by in ("board", "cli") else "cli"
                ask.expect = event_at if isinstance(event_at, str) else None
                if not ask.prompt or check_text(ask.prompt):
                    return {"ok": False, "error": "usage_error"}
            if self.closing:
                return {"ok": False, "error": "launcher_ended"}
            self.requests.put(ask)
            if self.closing:
                self.drain()
            ask.done.wait(self.grace + 30)
            return {"ok": ask.done.is_set() and ask.error is None, "error": ask.error,
                    "run": public(cast(runs.Run, runs.read(self.root, self.run_id) or {}))}
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def drain(self) -> None:
        """Answer the requests nobody will handle any more."""
        while True:
            try:
                ask = self.requests.get_nowait()
            except queue.Empty:
                return
            ask.error = "launcher_ended"
            ask.done.set()

    # ---- the child
    def environment(self) -> dict[str, str]:
        return {**os.environ, runs.RUN_VARIABLE: self.run_id, runs.STATE_VARIABLE: str(self.root)}

    def spawn(self, argv: list[str]) -> None:
        try:
            system.check_batch_arguments(argv, argv[1:])
            options: dict[str, Any] = {"cwd": self.cwd, "env": self.environment()}
            if sys.platform != "win32":
                self.saved_tty = None
                with contextlib.suppress(termios.error, OSError):
                    self.saved_tty = termios.tcgetattr(0)
                # A job of its own: killable as a whole, and it can own the terminal. The signals
                # the wrapper ignores are ignored by whatever it starts, so restore them first.
                options["process_group"] = 0
                for number in (signal.SIGTTOU, signal.SIGTSTP):
                    signal.signal(number, signal.SIG_DFL)
            else:
                # A console process group of its own, so a graceful stop (CTRL_BREAK) reaches only the
                # agent, never the shell or whatever else shares the console. Its TUI reads Ctrl+C as a key.
                options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            self.child = subprocess.Popen(argv, **options)  # no pipes: the agent owns the terminal
        except (OSError, FactoryError) as exc:
            raise FactoryError("launch_failed", f"cannot start the agent: {exc}", EXIT_ERROR) from exc
        finally:
            if sys.platform != "win32":
                signal.signal(signal.SIGTTOU, signal.SIG_IGN)  # so the wrapper may hand the terminal over
                signal.signal(signal.SIGTSTP, signal.SIG_IGN)
        if sys.platform != "win32":
            self.give_terminal(self.child.pid)
        else:
            windows_close_job(self.job)  # the previous agent's job, if any
            self.job = windows_job(self.child)
        self.leftovers_done = False
        run = self.patch(status="running", child={"pid": self.child.pid, "start": system.process_start(
            self.child.pid)}, ended_at=None, end_reason=None, exit_code=None, signal=None)
        if run["started_at"] is None:
            self.patch(started_at=runs.now())

    def give_terminal(self, group: int) -> None:
        if sys.platform != "win32" and self.interactive:
            with contextlib.suppress(OSError):
                os.tcsetpgrp(0, group)

    def running(self) -> bool:
        """Whether the agent runs. The first time it is seen gone, whatever it left behind is killed:
        later its group id could belong to someone else."""
        if self.child is None:
            return False
        if self.child.poll() is None:
            return True
        self.kill_leftovers()
        return False

    def kill_leftovers(self) -> None:
        if not self.leftovers_done:
            self.leftovers_done = True
            self.signal_child(graceful=False)

    def stop_child(self) -> None:
        """Ask the agent to stop, kill it (and everything it started) if it takes longer than the grace.
        Nothing happens to an agent that already ended."""
        if self.child is None or not self.running():
            return
        self.signal_child(graceful=True)
        try:
            self.child.wait(self.grace)
        except subprocess.TimeoutExpired:
            self.signal_child(graceful=False)
            self.child.wait()
        self.leftovers_done = False
        self.kill_leftovers()

    def signal_child(self, graceful: bool) -> None:
        assert self.child is not None
        if graceful and sys.platform != "win32":
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.child.pid, signal.SIGTERM)
        elif graceful:
            windows_break(self.child.pid)
        elif sys.platform != "win32":
            system.kill_tree(self.child)
        else:
            windows_terminate(self.job, self.child)

    def after_child(self) -> None:
        """The agent is gone: take the terminal back and leave it usable."""
        assert self.child is not None
        if sys.platform != "win32":
            self.give_terminal(os.getpgrp())
            if self.saved_tty is not None:
                with contextlib.suppress(termios.error, OSError):
                    termios.tcsetattr(0, termios.TCSANOW, self.saved_tty)
            if self.interactive:
                self.out(RESET_SCREEN)

    def finish(self, reason: str) -> None:
        assert self.child is not None
        run = cast(runs.Run, runs.read(self.root, self.run_id) or {})
        state = run.get("agent_state")
        self.patch(status="finished", ended_at=runs.now(), end_reason=reason, **exit_fields(self.child.returncode),
                   agent_state=state if state in ("error", "limited") else "ended")

    def terminal_alive(self) -> bool:
        if sys.platform == "win32" or not self.interactive:
            return True
        try:
            os.tcgetpgrp(0)
            return True
        except OSError:  # EIO / ENOTTY after a hangup
            return False

    # ---- requests
    def restart(self, ask: Request) -> None:
        self.resume(ask, ask.prompt or CONTINUE_PROMPT)

    def reply(self, ask: Request) -> None:
        """The person's text to the agent: only when it asks or is idle and the sender saw its last event, then
        the same stop-and-resume as `restart`, with the text framed as the person's answer. The record is read
        here, one request at a time, so of two replies only the first is delivered. Nothing is stopped when
        the answer is no, and the text is neither printed nor kept (the record gets a short masked excerpt)."""
        run = cast(runs.Run, runs.read(self.root, self.run_id) or {})
        refusal = reply_refusal(run, ask.expect)
        if refusal:
            ask.error = refusal
            return
        self.resume(ask, frame_reply(ask.kind, self.run_id, ask.prompt or ""), reply=True)

    def resume(self, ask: Request, prompt: str, reply: bool = False) -> None:
        """Stop the agent and start it again on the same session in the same terminal, with `prompt`."""
        run = cast(runs.Run, runs.read(self.root, self.run_id) or {})
        try:
            argv = agents.resume_argv(self.provider, run.get("session_id"), prompt,
                                      run.get("model"), run.get("effort"), self.cwd,
                                      _hook_settings(self.provider, self.root, self.cwd),
                                      mcp=run.get("mcp", "all"))
            if reply:  # before the agent is stopped: a text that cannot be passed leaves it as it is
                try:
                    system.check_batch_arguments(argv, argv[1:])
                except FactoryError as exc:
                    raise FactoryError("reply_unsafe", "unsafe arguments", EXIT_PRECONDITION) from exc
        except FactoryError as exc:
            ask.error = exc.code
            return
        self.stop_child()
        self.after_child()

        def starting(current: runs.Run) -> None:
            cast(dict[str, Any], current).update(restarts=int(run.get("restarts") or 0) + 1,
                                                 agent_state="starting", error=None)
            if reply:
                runs.note_reply(current, ask.kind, ask.by, ask.prompt or "", "resumed")

        runs.update(self.root, self.run_id, starting)
        self.ended = False
        self.out(f"\r\n[swfactory] {'answer from the board — resuming' if reply else 'restarting'} {run['id']}\r\n")
        try:
            self.spawn(argv)
        except FactoryError as exc:
            ask.error = exc.code
            self.reason = "launch_failed"
            self.patch(status="finished", ended_at=runs.now(), end_reason="launch_failed", agent_state="ended",
                       error=mask_secrets(exc.message))
            self.ended = True
            if reply:
                def failed(current: runs.Run) -> None:
                    if current.get("replies"):
                        current["replies"][-1]["outcome"] = "launch_failed"

                runs.update(self.root, self.run_id, failed)

    def review_over(self, ended: bool = False, now: bool = False) -> bool:
        """For a reviewer's run: let `supervise_review` (`reviews.supervise`) deliver the report
        its agent saved and say whether the review is over, so that the agent is closed. It never fails the
        launcher."""
        if not self.reviewer or self.supervise_review is None or (not now and time.monotonic() < self.review_look):
            return False
        self.review_look = time.monotonic() + REVIEW_LOOK_SECONDS
        try:
            return self.supervise_review(self.root, cast(runs.Run, runs.read(self.root, self.run_id) or {}), ended)
        except Exception:  # noqa: BLE001 - delivering is a courtesy: the agent's own result stands
            return False

    def poll_enter(self) -> bool:
        """Whether the person pressed Enter (or closed the input). Only read while no agent owns the terminal."""
        if sys.platform == "win32":
            import msvcrt

            while msvcrt.kbhit():
                if msvcrt.getwch() in "\r\n":
                    return True
            return False
        ready, _, _ = select.select([0], [], [], 0)
        if not ready:
            return False
        try:
            data = os.read(0, 4096)
        except OSError:
            return False
        return not data or b"\n" in data

    def loop(self) -> str:
        """Watch the agent until it ends and the wrapper has nothing left to do; why it ended."""
        while True:
            try:
                ask: Request | None = self.requests.get(timeout=POLL_SECONDS)
            except queue.Empty:
                ask = None
            if self.terminated.is_set() or self.hangup.is_set() or not self.terminal_alive():
                if not self.ended:  # an end already recorded stays as it was
                    self.reason = "wrapper_terminated" if self.terminated.is_set() and not self.hangup.is_set() \
                        else "terminal_closed"
                    self.stop_child()
                    self.after_child()
                    self.finish(self.reason)
                return self.reason
            if ask is not None and ask.command == "stop":
                if not self.ended:  # a stop after the agent ended leaves that end as it is
                    self.reason = "stopped" if self.running() else "exited"
                    self.stop_child()
                    self.after_child()
                    self.finish(self.reason)
                ask.done.set()  # only now: the final state is on disk
                return self.reason
            if ask is not None:
                if ask.command == "reply":
                    self.reply(ask)
                else:
                    self.restart(ask)
                ask.done.set()
                continue
            if self.ended:
                if not self.interactive or self.poll_enter():
                    return self.reason
                continue
            if self.running():
                if self.review_over():  # recorded or cancelled: close the agent, nobody waits for Enter
                    self.out("\r\n[swfactory] the review is over: closing the reviewer\r\n")
                    self.reason = "stopped"
                    self.stop_child()
                    self.after_child()
                    self.finish(self.reason)
                    return self.reason
                continue
            self.reason = "exited"
            self.after_child()
            self.finish("exited")
            self.ended = True
            if self.review_over(ended=True, now=True):  # it delivered or its review was over: nothing to read
                return self.reason
            if self.interactive:
                code = shell_code(cast(runs.Run, runs.read(self.root, self.run_id) or {}))
                self.out(f"\r\nagent ended (exit {code}) — press Enter to close\r\n")

    # ---- life of the wrapper
    def install_signals(self) -> None:
        if sys.platform != "win32":
            signal.signal(signal.SIGINT, lambda *_: None)  # Ctrl+C is for the agent, never for the wrapper
            signal.signal(signal.SIGHUP, lambda *_: self.hangup.set())
            signal.signal(signal.SIGTERM, lambda *_: self.terminated.set())
        else:
            signal.signal(signal.SIGINT, lambda *_: None)
            install_console_handler(self)

    def setup(self, run: runs.Run) -> bool:
        """Run the workspace's setup hook in this terminal before the first agent starts, once per workspace:
        launches that start together wait on a lock, and the ones that find the hook already done by another
        run of the task skip it. When it fails the agent is not started: the run ends as `setup_failed` and
        the terminal stays open to be read."""
        hook = cast(records.RunSetup, run["setup"])
        with system.exclusive_lock(workspaces.setup_lock(Path(self.cwd))):
            for other in runs.list_runs(self.root, run["subject"]):
                done = cast(records.RunSetup, other.get("setup") or {})
                if (other["id"] != run["id"] and done.get("exit_code") == 0
                        and workspaces.same_folder(Path(other["cwd"]), Path(self.cwd))):
                    self.out(f"[swfactory] setup already done by {other['id']}\n")
                    patched: records.RunSetup = {**hook, "exit_code": 0, "at": done.get("at") or runs.now()}
                    self.patch(setup=patched)
                    return True
            return self.run_setup(run)

    def relay(self, process: subprocess.Popen[str]) -> None:
        """Show the hook's output in the terminal line by line, masked."""
        assert process.stdout is not None
        with contextlib.suppress(OSError, ValueError):
            for line in process.stdout:
                self.out(line)

    def run_setup(self, run: runs.Run) -> bool:
        hook = cast(records.RunSetup, run["setup"])
        self.out(f"[swfactory] setup: {mask_secrets(hook['command'])}\n")
        code: int | None = None
        try:
            process = subprocess.Popen(workspaces.shell_command(hook["command"]), cwd=self.cwd,
                                       env={**os.environ, **hook.get("env", {})}, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       encoding="utf-8", errors="replace", **system.own_group())
            reader = threading.Thread(target=self.relay, args=(process,), daemon=True)
            reader.start()
            while code is None:
                try:
                    code = process.wait(POLL_SECONDS)
                except subprocess.TimeoutExpired:
                    if self.terminated.is_set() or self.hangup.is_set():
                        system.kill_tree(process)
                        process.wait()
                        code = 128
            reader.join(5)
        except OSError as exc:
            self.out(f"[swfactory] the setup hook could not be started: {mask_secrets(str(exc))}\n")
            code = 127
        done: records.RunSetup = {**hook, "exit_code": code, "at": runs.now()}
        if code == 0:
            self.patch(setup=done)
            return True
        self.out(f"[swfactory] setup failed (exit {code}): the agent was not started. Fix the cause and run "
                 f"`swfactory task setup {run['subject']['id']}`, then launch again.\n")
        self.patch(setup=done, status="finished", ended_at=runs.now(), end_reason="setup_failed", control=None,
                   exit_code=code, agent_state="ended", error=f"the setup hook failed (exit {code})")
        self.reason, self.ended = "setup_failed", True
        if self.interactive:
            self.out("press Enter to close\r\n")
        return False

    def run(self, first_argv: Callable[[], list[str]], run: runs.Run) -> int:
        self.install_signals()
        self.serve()
        wrapper: records.RunProcess = {"pid": os.getpid(), "start": system.process_start(os.getpid())}

        def claim(current: runs.Run) -> None:
            if current["status"] == "finished" and not current.get("wrapper"):
                # Abandoned before it started (a relaunch or a recover gave up on it): too late to claim it.
                raise FactoryError("run_abandoned", f"{current['id']} was abandoned before it started",
                                   EXIT_CONFLICT, next=f"swfactory agent status {current['id']}")
            current_wrapper = current.get("wrapper")
            if (runs.liveness(current) == "alive"
                    and (current_wrapper.get("pid") if current_wrapper else None) != os.getpid()):
                raise FactoryError("run_busy", f"{current['id']} is already supervised by another launcher",
                                   EXIT_CONFLICT, next=f"swfactory agent status {current['id']}")
            cast(dict[str, Any], current).update(
                status="starting", wrapper=wrapper, child=None, control={"port": self.port, "token": self.token},
                ended_at=None, end_reason=None, exit_code=None, signal=None, error=None, session_id=self.session,
            )

        runs.update(self.root, self.run_id, claim)
        if sys.stdout.isatty():
            self.out(title_sequence(run["title"]))
        self.out(banner(run) + "\n")
        if not run.get("setup") or self.setup(run):
            try:
                self.spawn(first_argv())
            except FactoryError as exc:
                self.patch(status="finished", ended_at=runs.now(), end_reason="launch_failed", control=None,
                           error=mask_secrets(exc.message))
                raise
        try:
            self.loop()
        except BaseException:  # never leave the agent running with nobody watching it
            with contextlib.suppress(Exception):
                self.stop_child()
                self.after_child()
            raise
        finally:
            self.closing = True
            self.drain()
            self.finished.set()
            with contextlib.suppress(Exception):
                self.patch(control=None)
            # A `stop` is answered from a server thread after the loop returns: let it reach the client
            # before this process exits and takes the daemon threads with it.
            with self.replies:
                self.replies.wait_for(lambda: self.replying == 0, timeout=REPLY_SECONDS)
        return shell_code(cast(runs.Run, runs.read(self.root, self.run_id) or {}))


def run_agent(root: Path, run_id: str, supervise_review: Callable[[Path, runs.Run, bool], bool]) -> int:
    """Supervise the run `run_id` in this terminal; the exit code to end with."""
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", 3, next="swfactory agent status <run>")
    supervisor = Supervisor(root, run, grace_seconds(), supervise_review)
    if run.get("resume_session"):  # a run that goes on with an earlier session
        supervisor.session = str(run["resume_session"])
    elif agent_providers.get(run["provider"]).chooses_session_id:
        supervisor.session = str(uuid.uuid4())

    def first_argv() -> list[str]:
        # The real prompt is in a side file the opener left (the record's copy is masked). It is read,
        # once, after the run was claimed: a launcher that is refused leaves it for whoever owns the run.
        prompt = runs.take_prompt(root, run_id) or run["prompt"]
        hooks = _hook_settings(run["provider"], root, run["cwd"])
        if run.get("resume_session"):
            return agents.resume_argv(run["provider"], supervisor.session, prompt, run["model"], run["effort"],
                                      run["cwd"], hooks, mcp=run.get("mcp", "all"))
        return agents.launch_argv(run["provider"], prompt, run["model"], run["effort"], supervisor.session, hooks,
                                  mcp=run.get("mcp", "all"), cwd=run["cwd"])

    return supervisor.run(first_argv, run)


# ---- the client side

def control(run: runs.Run, command: str, prompt: str | None = None, timeout: float = 10.0,
            **extra: Any) -> dict[str, Any]:
    """Send `command` ("status", "stop", "restart", "reply") to the launcher of `run` and return its answer
    ({"ok", "error", "run"}); `extra` are more keys of the request. The record must hold the control token
    (read it with `runs.read`)."""
    info, wrapper = run.get("control"), run.get("wrapper")
    unreachable = FactoryError("run_unreachable", f"{run['id']} has no live launcher to talk to",
                               EXIT_UNAVAILABLE, next=f"swfactory agent status {run['id']}")
    if (not info or not info.get("port")
            or (wrapper and wrapper.get("pid") and not system.process_alive(wrapper["pid"], wrapper.get("start")))):
        raise unreachable
    request = json.dumps({"token": info.get("token", ""), "command": command, "prompt": prompt, **extra}) + "\n"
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


def check_text(text: str) -> str | None:
    """Why `text` cannot be sent to an agent (never the text itself), or None: it must have something in it, at
    most `REPLY_LIMIT` characters and no control characters but the line break and the tab."""
    if not text.strip():
        return "the text is empty"
    if len(text) > REPLY_LIMIT:
        return f"the text has {len(text)} characters; the limit is {REPLY_LIMIT}"
    if CONTROL_CHARACTERS.search(text.replace("\n", "").replace("\t", "")):
        return "the text has control characters"
    return None


def frame_reply(kind: str, run_id: str, text: str) -> str:
    """What the agent reads: that it is the person's own message, written on the board, and not an approval."""
    if kind == "changes":
        return (f"The person asks for changes from the board (run {run_id}). This is their message, not an "
                f"approval of anything: {text}")
    if kind == "note":
        return f"Note from swfactory (run {run_id}): {text}"
    return (f"The person answers from the board (run {run_id}). This is their own reply to your question or "
            f"message, not an approval of anything: {text}")


def reply_refusal(run: runs.Run, expect: str | None, alive: bool = True) -> str | None:
    """The code of why the person's text cannot go to this run's agent now, or None. Only the lead and the
    designer are answered; only while the agent asks or is idle (`alive`: its launcher runs, else a run that
    ended quietly is fine too), and only if `expect` (the `last_event_at` the sender saw) is still the last."""
    state = run.get("agent_state")
    if run.get("role") not in REPLY_ROLES:
        return "role_not_replyable"
    if alive and state in REPLY_BUSY:
        return "agent_busy"
    if state in ("waiting", "limited", "error") or (alive and state in REPLY_TERMINAL):
        return "needs_terminal"
    if expect is not None and run.get("last_event_at") != expect:
        return "reply_stale"
    return None


def reply(root: Path, run_id: str, text: str, kind: str = "answer", by: str = "cli",
          expect: str | None = None) -> dict[str, Any]:
    """Give the person's `text` to the agent of a run whose launcher is alive: it stops, and resumes the same
    session in the same terminal with the text as the person's answer (`Supervisor.reply`). The run's record
    (without the token). A refusal is a FactoryError whose code says why (see the module docstring), with
    nothing stopped; the text is never in it."""
    problem = check_text(text)
    if problem or kind not in REPLY_KINDS:
        raise FactoryError("usage_error", problem or f"kind must be one of {', '.join(REPLY_KINDS)}", EXIT_USAGE)
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", 3, next="swfactory agent status <run>")
    refusal = reply_refusal(run, expect)
    if refusal is None and not run.get("session_id"):
        refusal = "session_unknown"
    if refusal:
        raise reply_error(run_id, refusal)
    answer = control(run, "reply", text, grace_seconds() + 30, kind=kind, by=by, expect={"event_at": expect})
    if not answer.get("ok"):
        raise reply_error(run_id, str(answer.get("error") or ""))
    return {"run": answer["run"]}


def reply_error(run_id: str, code: str) -> FactoryError:
    """The refusal `code` of a reply, said in words (no text of the person's in it)."""
    said = {
        "agent_busy": "the agent is working: wait until it asks or stops, or leave a note",
        "needs_terminal": "it waits for something only its terminal can answer (a permission, a limit or an error)",
        "role_not_replyable": "only the lead and the designer can be answered",
        "reply_stale": "the agent moved on since that question; look at what it says now",
        "session_unknown": "its session is not known, so it cannot be resumed",
        "reply_unsafe": "this text cannot be passed to the agent's program here; send it from the terminal",
        "usage_error": "the text cannot be sent",
        "launcher_ended": "the agent's launcher is ending",
    }
    if code in said:
        return FactoryError(code, f"{run_id}: {said[code]}", REPLY_EXIT.get(code, EXIT_CONFLICT),
                            next=f"swfactory agent status {run_id}")
    if code.startswith("unknown command"):
        return FactoryError("reply_unsupported", f"{run_id} started before replying existed; send it from its "
                            "terminal", EXIT_PRECONDITION, next=f"swfactory agent status {run_id}")
    return FactoryError("control_refused", f"{run_id}: the launcher refused it", EXIT_ERROR)


def stop(root: Path, run_id: str | None) -> bool:
    """Stop the agent of a run that is alive (not an error if it cannot be reached) and say whether the run
    is not alive afterwards. A run that is not alive, or that never existed, has nothing to stop."""
    run = runs.read(root, run_id) if run_id else None
    if run is not None and run["status"] == "created":  # never started: it must not start later
        runs.abandon(root, run["id"])
        run = runs.read(root, run["id"])  # its launcher may have started it just before
    if run is None or runs.liveness(run) != "alive":
        return True
    with contextlib.suppress(FactoryError):
        control(run, "stop")
    return runs.liveness_of(root, run_id) != "alive"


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

    kernel = system.kernel32()
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        return None
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    handle = int(child._handle)  # type: ignore[attr-defined,unused-ignore]  # Popen keeps it on Windows
    kernel.AssignProcessToJobObject(job, handle)
    return job


def windows_close_job(job: Any) -> None:
    """Kill whatever is left in a finished agent's job and release it."""
    if sys.platform == "win32" and job:
        kernel = system.kernel32()
        kernel.TerminateJobObject(job, 1)
        kernel.CloseHandle(job)


def windows_break(group: int) -> None:
    """Ask the agent's console process group (started with CREATE_NEW_PROCESS_GROUP, so its id is
    the agent's pid) to stop with CTRL_BREAK. Never group 0: that is every process on the console."""
    if sys.platform == "win32" and group > 0:
        system.kernel32().GenerateConsoleCtrlEvent(1, group)


def windows_terminate(job: Any, child: subprocess.Popen[bytes]) -> None:
    """Kill the agent and everything in its job; without a job, the tree by `taskkill`."""
    if sys.platform != "win32":
        return
    if job:
        system.kernel32().TerminateJobObject(job, 1)
    else:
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
    system.kernel32().SetConsoleCtrlHandler(ctypes.cast(routine, ctypes.c_void_p), True)


def agent_usage(provider: str) -> dict[str, Any] | None:
    """Run the provider's usage CLI command (when it has one); None when unavailable or on any failure."""
    adapter = agent_providers.find(provider)
    if adapter is None or not adapter.usage_args:
        return None
    try:
        command = [*adapter.command(), *adapter.usage_args]
        completed = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=USAGE_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError, FactoryError):
        return None
    if completed.returncode != 0:
        return None
    try:
        parsed = json.loads(completed.stdout)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None
