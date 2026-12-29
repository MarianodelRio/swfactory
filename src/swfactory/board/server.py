"""Standard-library HTTP server and action dispatch for the local board."""

from __future__ import annotations

import contextlib
import functools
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
import urllib.request
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.app import design, planning, sync, task_catalog, task_merges, task_remote_checks
from swfactory.app import pilot as app_pilot
from swfactory.app.task_context import Context
from swfactory.board import audit as board_audit
from swfactory.board import cache as board_cache
from swfactory.board import collect as board_collect
from swfactory.board import daemon, details, timeline
from swfactory.board import merges as board_merges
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
    mask_secrets,
    ok_envelope,
)
from swfactory.store.state import TaskStore, now

MERGES_SECONDS = 60.0  # how often the server fetches origin and records merged tasks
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


def serve(main_checkout: Path, state_dir: Path, port: int, home: Path) -> None:
    """Serve the board in the foreground until stopped (`POST /stop` with the token in
    `board.json`, Ctrl-C or SIGTERM). It never stops by itself: the Autopilot runs inside it."""
    other = daemon.running(main_checkout, state_dir)
    if other:
        raise FactoryError("board_running", f"a board is already running at {other['url']}", EXIT_CONFLICT)
    token = secrets.token_urlsafe(24)
    # The page's own token for its actions: only in the page this process serves (read same-origin
    # only, thanks to the Host check), never in board.json, a snapshot or the CLI's answers.
    action_token = secrets.token_urlsafe(24)
    acting = threading.Lock()
    stopping = threading.Event()
    usage: dict[str, Any] = {"at": 0.0, "accounts": None, "base": None, "as_of": None}
    usage_caches = {provider.name: board_usage.UsageCache(functools.partial(board_usage.fetch_provider_usage, provider))
                    for provider in agent_providers.PROVIDERS if provider.usage_args}
    merges_at = [float("-inf")]

    def _run_job(name: str, fn: Callable[[], Any]) -> None:
        try:
            warnings = fn()
        except Exception as exc:  # noqa: BLE001 - a failing background job must not stop the board
            board_audit.log_failure(state_dir, name, f"{type(exc).__name__}: {exc}")
            return
        if warnings:
            for warning in warnings:
                board_audit.log_failure(state_dir, name, warning)

    def compute(jobs: bool) -> dict[str, Any]:
        ctx = Context(main_checkout, TaskStore(state_dir, {"via": "board_sync"}))  # fresh: Orca may have recovered
        if jobs and time.monotonic() - merges_at[0] > MERGES_SECONDS:
            # Recording a merge is a fact, not a decision: the one change the board makes on its
            # own (the person's clicks go through `act`). Set the timestamp first so a failing job
            # does not rerun every 2 s.
            merges_at[0] = time.monotonic()
            _run_job("sync.fetch", lambda: sync.fetch(main_checkout, state_dir, force=False))
            _run_job("task_merges.record_merges", lambda: task_merges.record_merges(ctx))
            _run_job("task_remote_checks.record_deploys", lambda: task_remote_checks.record_deploys(ctx))
        catalog = task_catalog.catalog(ctx, sync=False)
        if jobs:
            _run_job("planning.close_approved_designers", lambda: planning.close_approved_designers(ctx))
            _run_job("board_merges.watch_merges", lambda: board_merges.watch_merges(ctx, catalog=catalog))
        if usage["accounts"] is None or time.monotonic() - usage["at"] > board_usage.USAGE_SECONDS:
            usage.update(at=time.monotonic(), accounts=ctx.accounts(), base=ctx.base(), as_of=now())
        ctx.use_accounts(usage["accounts"])
        if usage["base"]:  # asked to Orca once a minute, with the usage; a failure is asked again at once
            ctx.use_base(usage["base"])
        orca_found = {name: (usage["accounts"] or {}).get(name) or {} for name in usage_caches}
        local_usage = {name: got for name, cache in usage_caches.items() if not (orca_found[name].get("session")
                       or orca_found[name].get("weekly")) and (got := cache.get()) is not None}
        return board_collect.collect(ctx, home, local_usage=local_usage, fetch_antigravity=False,
                                     orca_at=usage["as_of"], catalog=catalog,
                                     active_action=pilot_engine.active_action())

    refresh_failed = functools.partial(board_audit.log_failure, state_dir, "refresh")
    snapshot_cache = board_cache.Snapshot(compute, on_error=refresh_failed)
    pilot_engine = board_pilot.PilotEngine(main_checkout, state_dir, snapshot_cache, acting, stopping)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30  # an idle connection must not hold a thread forever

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
            path = self.path.split("?", 1)[0]
            if path == "/health":
                health = {"factory_board": True, "pid": os.getpid(), "repo": str(main_checkout)}
                return self._send(200, "application/json", json.dumps(health).encode("utf-8"))
            if path == "/":
                lang = board_page_mod.repo_language(main_checkout)
                html = board_page_mod.page(token=action_token, lang=lang).encode("utf-8")
                return self._send(200, "text/html; charset=utf-8", html)
            if path == "/api/board":
                try:
                    want_gz = _accepts_gzip(self.headers.get("Accept-Encoding"))
                    body, etag, is_gz = snapshot_cache.get_encoded(want_gz)
                    headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Accept-Encoding"}
                    if self.headers.get("If-None-Match") == etag:
                        return self._send(304, "application/json", b"", headers)
                    if is_gz:
                        headers["Content-Encoding"] = "gzip"
                    return self._send(200, "application/json", body, headers)
                except Exception as exc:  # the page shows it and keeps polling
                    return self._send_unexpected("/api/board", exc)
            if path == "/api/design":
                change = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("change") or [""])[0]
                try:
                    found = details.design_text(Context(main_checkout, TaskStore(state_dir)), change)
                except FactoryError as exc:
                    refused = mask_secrets(json.dumps({"error": exc.message})).encode("utf-8")
                    return self._send(_http_status(exc), "application/json", refused)
                except Exception as exc:  # noqa: BLE001
                    return self._send_unexpected("/api/design", exc)
                return self._send(200, "application/json", json.dumps(found).encode("utf-8"))
            if path == "/api/tokens":
                if not self._valid_token(action_token):
                    return self._send(403, "text/plain", b"forbidden")
                task_id = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("task") or [""])[0]
                try:
                    found = details.task_tokens(state_dir, task_id)
                except FactoryError as exc:
                    refused = mask_secrets(json.dumps({"code": exc.code, "error": exc.message})).encode("utf-8")
                    return self._send(_http_status(exc), "application/json", refused)
                except Exception as exc:  # noqa: BLE001
                    return self._send_unexpected("/api/tokens", exc, with_code=True)
                return self._send(200, "application/json", json.dumps(found).encode("utf-8"))
            if path == "/api/timeline":
                if not self._valid_token(action_token):
                    return self._send(403, "text/plain", b"forbidden")
                task_id = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("task") or [""])[0]
                try:
                    found = timeline.task_timeline(state_dir, task_id)
                except FactoryError as exc:
                    refused = mask_secrets(json.dumps({"code": exc.code, "error": exc.message})).encode("utf-8")
                    return self._send(_http_status(exc), "application/json", refused)
                except Exception as exc:  # noqa: BLE001
                    return self._send_unexpected("/api/timeline", exc, with_code=True)
                return self._send(200, "application/json", json.dumps(found).encode("utf-8"))
            self._send(404, "text/plain", b"not found")

        def _send_unexpected(self, route: str, exc: Exception, *, with_code: bool = False) -> None:
            msg = mask_secrets(f"{type(exc).__name__}: {exc}")
            board_audit.log_failure(state_dir, f"GET {route}", msg)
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
            # `/stop` takes the token in board.json (the CLI's); the page's actions take the action
            # token embedded in the live page. Neither one opens the other's door.
            expected = token if self.path == "/stop" else action_token if self.path in ACTIONS else None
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
                stopping.set()

        def _action(self) -> None:
            bound = self.server.server_port  # type: ignore[attr-defined]
            origin = self.headers.get("Origin")
            if origin is not None and origin not in (f"http://127.0.0.1:{bound}", f"http://localhost:{bound}"):
                self._drain()
                return self._send(403, "text/plain", b"forbidden")
            starting: str | None = None
            failure: FactoryError | None = None
            body: dict[str, Any] = {}
            store = TaskStore(state_dir, {"via": "board"})  # a person's click
            action = board_actions_registry.ACTIONS[self.path]
            try:
                body = self._json_body()
                if action.tracks_start:  # the card moves now, and a second Start is refused
                    task_id = design.full_id(board_actions_spec.read_text(body, "task"))
                    agent = board_actions_spec.read_agent(body, "agent")
                    board_actions_spec.read_agent(body, "reviewer")
                    starting = board_starts.begin_start(state_dir, task_id, agent, Context(main_checkout, store))
                    snapshot_cache.invalidate()
                # One action at a time: each reads state, then changes it. Requesting changes waits for the
                # launcher (up to its grace) and the launcher already takes one reply at a time, so it holds nobody.
                with contextlib.nullcontext() if not action.locked else acting:
                    data, warnings = act(self.path, body, Context(main_checkout, store))
                status, envelope = 200, ok_envelope(data, warnings)
            except FactoryError as exc:
                status, envelope, failure = _http_status(exc), error_envelope(exc), exc
            except Exception as exc:  # noqa: BLE001 - still answer with the contract
                board_audit.log_failure(state_dir, f"POST {self.path}", f"{type(exc).__name__}: {exc}")
                failure = FactoryError("unexpected_error", f"{type(exc).__name__}: {exc}", EXIT_ERROR)
                status, envelope = 500, error_envelope(failure)
            if starting:
                board_starts.end_start(state_dir, starting, failure)
            snapshot_cache.invalidate()  # the next poll shows what the action changed
            pilot_engine.wake()
            board_audit.log_action(state_dir / daemon.LOG_FILE, self.path, body, status,
                                   failure.code if failure else None)
            self._send(status, "application/json", mask_secrets(json.dumps(envelope)).encode("utf-8"))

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
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True  # the client went away: nobody to answer, nothing to report

        def log_message(self, format: str, *args: Any) -> None:
            pass

    try:
        server = _Server(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise FactoryError("board_port_busy", f"cannot listen on 127.0.0.1:{port}: {exc}", EXIT_UNAVAILABLE) from exc
    bound = server.server_address[1]
    info_path = state_dir / daemon.INFO_FILE
    info = {"pid": os.getpid(), "port": bound, "url": f"http://127.0.0.1:{bound}/", "started_at": now(),
            "repo": str(main_checkout), "token": token, "launch": os.environ.get(daemon.LAUNCH_VARIABLE)}
    pending = state_dir / f".{daemon.INFO_FILE}.{os.getpid()}.tmp"  # readers never see a half-written file
    pending.write_text(json.dumps(info) + "\n", encoding="utf-8")
    system.replace(pending, info_path)

    def watch() -> None:
        stopping.wait()  # `server.shutdown` cannot be called from the thread that serves
        pilot_engine.wake()
        server.shutdown()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    app_pilot.pause_on_board_start(Context(main_checkout, TaskStore(state_dir)))
    pilot_thread = pilot_engine.start()
    threading.Thread(target=watch, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        pilot_engine.wake()
        server.server_close()
        pilot_thread.join(timeout=5)
        snapshot_cache.close()
        if daemon.read_info(state_dir).get("token") == token:
            info_path.unlink(missing_ok=True)
