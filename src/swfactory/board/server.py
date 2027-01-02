"""Standard-library HTTP server and action dispatch for the local board."""

from __future__ import annotations

import contextlib
import functools
import gzip
import json
import os
import secrets
import signal
import socketserver
import sys
import threading
import time
import traceback
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.app.design import design
from swfactory.app.pilot import pilot as app_pilot
from swfactory.app.task_context import Context
from swfactory.board import audit as board_audit
from swfactory.board import cache as board_cache
from swfactory.board import collect as board_collect
from swfactory.board import daemon, details, timeline
from swfactory.board import jobs as board_jobs
from swfactory.board import page as board_page_mod
from swfactory.board import pilot as board_pilot
from swfactory.board import starts as board_starts
from swfactory.board import usage as board_usage
from swfactory.board.actions import registry as board_actions_registry
from swfactory.board.actions import spec as board_actions_spec
from swfactory.core import system
from swfactory.core.output import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_PRECONDITION,
    EXIT_UNAVAILABLE,
    EXIT_USAGE,
    FactoryError,
    error_envelope,
    ok_envelope,
    redact_secrets,
)
from swfactory.store import config
from swfactory.store.state import TaskStore, now

APPROVE_DESIGN = "/api/changes/approve"
SET_GROUP = "/api/changes/group"
TODO_TASK = "/api/tasks/todo"
LAUNCH_TASK = "/api/tasks/launch"
APPROVE_CATEGORY = "/api/tasks/approve-category"
FOCUS_TERMINAL = "/api/terminal"
STOP_RUN = "/api/runs/stop"
MERGE_TASK = "/api/tasks/merge"
ADD_IDEA = "/api/ideas/add"
EDIT_IDEA = "/api/ideas/edit"
DROP_IDEA = "/api/ideas/drop"
DESIGN_IDEA = "/api/ideas/design"
IMPROVE_START = "/api/improve/start"
PILOT_MODE = "/api/pilot/mode"
PILOT_PAUSE = "/api/pilot/pause"
SET_CONFIG = "/api/config"
SET_AGENTS = "/api/config/agents"
ACTIONS = tuple(board_actions_registry.ACTIONS)
MAX_BODY = 16 * 1024


def act(route: str, body: dict[str, Any], ctx: Context) -> tuple[Mapping[str, Any], list[str]]:
    """Run one board action; a bad or impossible request is a FactoryError, like in the CLI."""
    return board_actions_registry.act(route, body, ctx)


def _http_status(error: FactoryError) -> int:
    if error.code.endswith("_not_found"):
        return 404
    return {EXIT_USAGE: 400, EXIT_PRECONDITION: 409, EXIT_CONFLICT: 409, EXIT_UNAVAILABLE: 503}.get(
        error.exit_code, 500)


def _accepts_gzip(header: str | None) -> bool:
    """Whether the request's `Accept-Encoding` header permits gzip."""
    if not header:
        return False
    for part in header.split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() == "gzip":
            for param in params.split(";"):
                k, _, v = param.strip().partition("=")
                if k.strip().lower() == "q":
                    try:
                        return float(v.strip()) > 0
                    except ValueError:
                        return False
            return True
    return False


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        # HTTPServer looks up the host's name (socket.getfqdn), which can hang for a long time on
        # macOS; the board only listens on 127.0.0.1 and never needs that name.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Only the error's type and where it happened: its message could hold a secret.
        kind, _, tb = sys.exc_info()
        where = traceback.extract_tb(tb)[-1] if tb else None
        place = f" at {Path(where.filename).name}:{where.lineno}" if where else ""
        print(f"board: unexpected {kind.__name__ if kind else 'error'} while answering a request{place}",
              file=sys.stderr)


@dataclass
class _BoardState:
    """Shared state closed over by the board HTTP handler and background refresh."""

    main_checkout: Path
    state_dir: Path
    home: Path
    token: str
    action_token: str
    acting: threading.Lock
    stopping: threading.Event
    usage: dict[str, Any]
    usage_caches: dict[str, board_usage.UsageCache] = field(init=False)
    snapshot_cache: board_cache.Snapshot = field(init=False)
    jobs: board_jobs.Jobs = field(init=False)
    pilot_engine: board_pilot.PilotEngine = field(init=False)

    def _fetch_usage(self, provider: agent_providers.AgentProvider) -> dict[str, Any] | None:
        return board_usage.fetch_provider_usage(provider, self.home, self.usage.get("accounts"))

    def compute(self) -> dict[str, Any]:
        # Fresh Context: Orca may have recovered.
        ctx = Context(self.main_checkout, TaskStore(self.state_dir, {"via": "board_sync"}))
        if self.usage["accounts"] is None or time.monotonic() - self.usage["at"] > board_usage.USAGE_SECONDS:
            self.usage.update(at=time.monotonic(), accounts=ctx.accounts(), base=ctx.base(), as_of=now())
        ctx.use_accounts(self.usage["accounts"])
        if self.usage["base"]:  # asked to Orca once a minute, with the usage; a failure is asked again at once
            ctx.use_base(self.usage["base"])
        orca_found = {name: (self.usage["accounts"] or {}).get(name) or {} for name in self.usage_caches}
        local_usage = {
            name: got
            for name, cache in self.usage_caches.items()
            if not (orca_found[name].get("session") or orca_found[name].get("weekly"))
            and (got := cache.get()) is not None
        }
        board = board_collect.collect(
            ctx,
            self.home,
            local_usage=local_usage,
            fetch_usage=False,
            orca_at=self.usage["as_of"],
            active_action=self.pilot_engine.active_action(),
            fetch_remote=False,
        )
        self.jobs.poke()  # GitHub and fetch run behind the board, only while a page or the Pilot asks for it
        return board


def _make_state(main_checkout: Path, state_dir: Path, home: Path) -> _BoardState:
    state = _BoardState(
        main_checkout=main_checkout,
        state_dir=state_dir,
        home=home,
        token=secrets.token_urlsafe(24),
        # The page's own token for its actions: only in the page this process serves (read same-origin
        # only, thanks to the Host check), never in board.json, a snapshot or the CLI's answers.
        action_token=secrets.token_urlsafe(24),
        acting=threading.Lock(),
        stopping=threading.Event(),
        usage={"at": 0.0, "accounts": None, "base": None, "as_of": None},
    )
    state.usage_caches = {
        provider.name: board_usage.UsageCache(functools.partial(state._fetch_usage, provider))
        for provider in agent_providers.PROVIDERS
        if provider.usage_source
    }
    refresh_failed = functools.partial(board_audit.log_failure, state_dir, "refresh")
    state.snapshot_cache = board_cache.Snapshot(state.compute, on_error=refresh_failed)
    state.jobs = board_jobs.Jobs(main_checkout, state_dir, state.snapshot_cache.invalidate)
    state.pilot_engine = board_pilot.PilotEngine(
        main_checkout, state_dir, state.snapshot_cache, state.acting, state.stopping, state.jobs
    )
    return state


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30  # an idle connection must not hold a thread forever
    _state: _BoardState

    def _allowed(self) -> bool:
        bound = self.server.server_port  # type: ignore[attr-defined]
        if self.headers.get("Host") in (f"127.0.0.1:{bound}", f"localhost:{bound}"):
            return True
        self._drain()
        self._send(403, "text/plain", b"forbidden")  # another site through DNS rebinding
        return False

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        if not self._allowed():
            return
        state = self._state
        path = self.path.split("?", 1)[0]
        if path == "/health":
            health = {"factory_board": True, "pid": os.getpid(), "repo": str(state.main_checkout)}
            return self._send(200, "application/json", json.dumps(health).encode("utf-8"))
        if path == "/":
            lang = board_page_mod.repo_language(state.main_checkout)
            raw, gz, etag = board_page_mod.page_encoded(token=state.action_token, lang=lang)
            want_gz = _accepts_gzip(self.headers.get("Accept-Encoding"))
            headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Accept-Encoding"}
            if self.headers.get("If-None-Match") == etag:
                return self._send(304, "text/html; charset=utf-8", b"", headers)
            if want_gz:
                headers["Content-Encoding"] = "gzip"
                return self._send(200, "text/html; charset=utf-8", gz, headers)
            return self._send(200, "text/html; charset=utf-8", raw, headers)
        if path == "/api/board":
            try:
                want_gz = _accepts_gzip(self.headers.get("Accept-Encoding"))
                body, etag = state.snapshot_cache.get()
                headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Accept-Encoding"}
                if self.headers.get("If-None-Match") == etag:
                    return self._send(304, "application/json", b"", headers)
                if want_gz:
                    body, etag, _ = state.snapshot_cache.get_encoded(True)
                    headers["ETag"] = etag
                    headers["Content-Encoding"] = "gzip"
                return self._send(200, "application/json", body, headers)
            except Exception as exc:  # the page shows it and keeps polling
                return self._send_unexpected("/api/board", exc)
        if path == "/api/design":
            change = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("change") or [""])[0]
            try:
                found = details.design_text(Context(state.main_checkout, TaskStore(state.state_dir)), change)
            except FactoryError as exc:
                refused = redact_secrets(json.dumps({"error": exc.message})).encode("utf-8")
                return self._send(_http_status(exc), "application/json", refused)
            except Exception as exc:  # noqa: BLE001
                return self._send_unexpected("/api/design", exc)
            return self._send_json(found)
        if path == "/api/tokens":
            if not self._valid_token(state.action_token):
                return self._send(403, "text/plain", b"forbidden")
            task_id = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("task") or [""])[0]
            try:
                found = details.task_tokens(state.state_dir, task_id)
            except FactoryError as exc:
                refused = redact_secrets(json.dumps({"code": exc.code, "error": exc.message})).encode("utf-8")
                return self._send(_http_status(exc), "application/json", refused)
            except Exception as exc:  # noqa: BLE001
                return self._send_unexpected("/api/tokens", exc, with_code=True)
            return self._send_json(found)
        if path == "/api/timeline":
            if not self._valid_token(state.action_token):
                return self._send(403, "text/plain", b"forbidden")
            task_id = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("task") or [""])[0]
            try:
                found = timeline.task_timeline(state.state_dir, task_id)
            except FactoryError as exc:
                refused = redact_secrets(json.dumps({"code": exc.code, "error": exc.message})).encode("utf-8")
                return self._send(_http_status(exc), "application/json", refused)
            except Exception as exc:  # noqa: BLE001
                return self._send_unexpected("/api/timeline", exc, with_code=True)
            return self._send_json(found)
        self._send(404, "text/plain", b"not found")

    def _send_json(self, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        headers = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
        if _accepts_gzip(self.headers.get("Accept-Encoding")):
            body = gzip.compress(body, compresslevel=1)
            headers["Content-Encoding"] = "gzip"
        self._send(200, "application/json", body, headers)

    def _send_unexpected(self, route: str, exc: Exception, *, with_code: bool = False) -> None:
        msg = redact_secrets(f"{type(exc).__name__}: {exc}")
        board_audit.log_failure(self._state.state_dir, f"GET {route}", msg)
        payload: dict[str, Any] = {"code": "unexpected_error", "error": msg} if with_code else {"error": msg}
        self._send(500, "application/json", json.dumps(payload).encode("utf-8"))

    def _valid_token(self, expected: str | None) -> bool:
        sent = self.headers.get(daemon.TOKEN_HEADER, "")
        return expected is not None and sent.isascii() and secrets.compare_digest(sent, expected)

    def _drain(self) -> None:
        """Read a refused request's body first: answering without reading it makes some
        systems (Windows) reset the connection before the client reads the answer."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if 0 < length <= MAX_BODY:
            self.rfile.read(length)

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        if not self._allowed():
            return
        state = self._state
        # `/stop` takes the token in board.json (the CLI's); the page's actions take the action
        # token embedded in the live page. Neither one opens the other's door.
        expected = state.token if self.path == "/stop" else state.action_token if self.path in ACTIONS else None
        if not self._valid_token(expected):
            self._drain()
            return self._send(403, "text/plain", b"forbidden")
        if self.path in ACTIONS:
            return self._action()
        try:
            self.close_connection = True
            self._send(200, "application/json", b'{"stopping": true}',
                       {"Cache-Control": "no-store", "Connection": "close"})
        finally:
            # An authenticated stop remains valid if the client disconnects mid-response.
            state.stopping.set()

    def _action(self) -> None:
        state = self._state
        bound = self.server.server_port  # type: ignore[attr-defined]
        origin = self.headers.get("Origin")
        if origin is not None and origin not in (f"http://127.0.0.1:{bound}", f"http://localhost:{bound}"):
            self._drain()
            return self._send(403, "text/plain", b"forbidden")
        starting: str | None = None
        failure: FactoryError | None = None
        body: dict[str, Any] = {}
        store = TaskStore(state.state_dir, {"via": "board"})  # a person's click
        action = board_actions_registry.ACTIONS[self.path]
        try:
            body = self._json_body()
            if action.tracks_start:  # the card moves now, and a second Start is refused
                task_id = design.full_id(board_actions_spec.read_text(body, "task"))
                agent = board_actions_spec.read_agent(body, "agent")
                board_actions_spec.read_agent(body, "reviewer")
                starting = board_starts.begin_start(state.state_dir, task_id, agent,
                                                    Context(state.main_checkout, store))
                state.snapshot_cache.invalidate()
            # One action at a time: each reads state, then changes it. Requesting changes waits for the
            # launcher (up to its grace) and the launcher already takes one reply at a time, so it holds nobody.
            with contextlib.nullcontext() if not action.locked else state.acting:
                data, warnings = act(self.path, body, Context(state.main_checkout, store))
            status, envelope = 200, ok_envelope(data, warnings)
        except FactoryError as exc:
            status, envelope, failure = _http_status(exc), error_envelope(exc), exc
        except Exception as exc:  # noqa: BLE001 - still answer with the contract
            board_audit.log_failure(state.state_dir, f"POST {self.path}", f"{type(exc).__name__}: {exc}")
            failure = FactoryError("unexpected_error", f"{type(exc).__name__}: {exc}", EXIT_ERROR)
            status, envelope = 500, error_envelope(failure)
        if starting:
            board_starts.end_start(state.state_dir, starting, failure)
        state.snapshot_cache.invalidate()  # the next poll shows what the action changed
        state.pilot_engine.wake()
        board_audit.log_action(state.state_dir / daemon.LOG_FILE, self.path, body, status,
                               failure.code if failure else None)
        self._send(status, "application/json", redact_secrets(json.dumps(envelope)).encode("utf-8"))

    def _json_body(self) -> dict[str, Any]:
        if self.headers.get_content_type() != "application/json":
            raise FactoryError("usage_error", "send the action as application/json", EXIT_USAGE)
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise FactoryError("usage_error", "Content-Length is required", EXIT_USAGE) from None
        if not 0 <= length <= MAX_BODY:
            raise FactoryError("usage_error", f"the action body must be at most {MAX_BODY} bytes", EXIT_USAGE)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise FactoryError("usage_error", "the action body is not JSON", EXIT_USAGE) from None
        if not isinstance(body, dict):
            raise FactoryError("usage_error", "the action body must be a JSON object", EXIT_USAGE)
        return body

    def _send(self, status: int, kind: str, body: bytes, headers: dict[str, str] | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            send_headers = headers or {"Cache-Control": "no-store"}
            for name, value in send_headers.items():
                self.send_header(name, value)
            if status >= 400:
                if "Connection" not in send_headers:
                    self.send_header("Connection", "close")
                self.close_connection = True
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True  # the client went away: nobody to answer, nothing to report

    def log_message(self, format: str, *args: Any) -> None:
        pass


def serve_repo(main_checkout: Path, state_dir: Path, port: int | None, home: Path) -> dict[str, bool]:
    """Load the configured board port when omitted and serve the board in the foreground."""
    cfg = config.load_config(main_checkout / ".factory" / "config.toml")
    serve(main_checkout, state_dir, cfg["board"]["port"] if port is None else port, home)
    return {"stopped": True}


def serve(main_checkout: Path, state_dir: Path, port: int, home: Path) -> None:
    """Serve the board in the foreground until stopped (`POST /stop` with the token in
    `board.json`, Ctrl-C or SIGTERM). It never stops by itself: the Autopilot runs inside it."""
    other = daemon.running(main_checkout, state_dir)
    if other:
        raise FactoryError("board_running", f"a board is already running at {other['url']}", EXIT_CONFLICT)
    state = _make_state(main_checkout, state_dir, home)
    handler_cls = type("_BoundHandler", (_Handler,), {"_state": state})
    try:
        server = _Server(("127.0.0.1", port), handler_cls)
    except OSError as exc:
        raise FactoryError("board_port_busy", f"cannot listen on 127.0.0.1:{port}: {exc}", EXIT_UNAVAILABLE) from exc
    bound = server.server_address[1]
    info_path = state_dir / daemon.INFO_FILE
    info = {"pid": os.getpid(), "port": bound, "url": f"http://127.0.0.1:{bound}/", "started_at": now(),
            "repo": str(main_checkout), "token": state.token, "launch": os.environ.get(daemon.LAUNCH_VARIABLE)}
    system.write_atomic(info_path, json.dumps(info) + "\n")

    def watch() -> None:
        state.stopping.wait()  # `server.shutdown` cannot be called from the thread that serves
        state.pilot_engine.wake()
        server.shutdown()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: state.stopping.set())
    app_pilot.pause_on_board_start(Context(main_checkout, TaskStore(state_dir)))
    state.jobs.start()
    pilot_thread = state.pilot_engine.start()
    threading.Thread(target=watch, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        state.stopping.set()
        state.pilot_engine.wake()
        server.server_close()
        state.jobs.close()
        _wait_for_acting(state.acting, STOP_ACTION_WAIT_SECONDS)
        pilot_thread.join(timeout=5)
        state.snapshot_cache.close()
        if daemon.read_info(state_dir).get("token") == state.token:
            info_path.unlink(missing_ok=True)


STOP_ACTION_WAIT_SECONDS = 60.0


def _wait_for_acting(acting: threading.Lock, timeout: float) -> None:
    """Wait up to `timeout` seconds for a running action or Pilot step to finish before exiting."""
    if acting.acquire(blocking=False):
        acting.release()
        return
    print("board: waiting for a running action to finish before stopping...", flush=True)
    if acting.acquire(timeout=timeout):
        acting.release()
