"""Detached board server lifecycle: start, stop, status, and browser open."""

from __future__ import annotations

import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from swfactory import config, orca, system
from swfactory.output import EXIT_ERROR, FactoryError

START_TIMEOUT = 10.0
INFO_FILE = "board.json"
LOCK_FILE = "board.lock"
TOKEN_HEADER = "X-Swfactory-Token"
LAUNCH_VARIABLE = "SWFACTORY_BOARD_LAUNCH"
LOG_FILE = "board.log"


def read_info(state_dir: Path) -> dict[str, Any]:
    try:
        info = json.loads((state_dir / INFO_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def _health(info: dict[str, Any]) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(info['port'])}/health", timeout=2) as reply:
            health = json.loads(reply.read())
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):  # also one dying mid-answer
        return None
    return health if isinstance(health, dict) and health.get("factory_board") else None


def running(main_checkout: Path, state_dir: Path) -> dict[str, Any] | None:
    """The board serving this repository and answering, or None. An info file nobody answers for
    (checked twice, in case the board is just busy) is removed."""
    info = read_info(state_dir)
    if not info:
        return None
    for _ in range(2):
        health = _health(info)
        if health and health.get("pid") == info.get("pid") and health.get("repo") == str(main_checkout):
            return info
    (state_dir / INFO_FILE).unlink(missing_ok=True)
    return None


def _free_port(preferred: int) -> int:
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            return 0  # the server picks a free one


def start(main_checkout: Path, state_dir: Path, port: int | None) -> dict[str, Any]:
    """Start the board in the background, or return the one already running."""
    with system.exclusive_lock(state_dir / LOCK_FILE):  # two quick `board open` never launch two
        current = running(main_checkout, state_dir)
        if current:
            return {**_public(current), "running": True, "started": False}
        cfg = config.load_config(main_checkout / ".factory" / "config.toml")
        chosen = _free_port(port or cfg["board"]["port"])
        launch = secrets.token_hex(8)
        with (state_dir / LOG_FILE).open("a", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "swfactory", "board", "serve", "--port", str(chosen)],
                cwd=main_checkout, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                env={**os.environ, LAUNCH_VARIABLE: launch}, **system.detached(),
            )
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline and process.poll() is None:
            info = read_info(state_dir)
            if info.get("launch") == launch and _health(info):
                return {**_public(info), "running": True, "started": True}
            time.sleep(0.1)
        if process.poll() is None:
            process.terminate()
    raise FactoryError("board_not_started", f"the board did not start; see {state_dir / LOG_FILE}", EXIT_ERROR)


def _public(info: dict[str, Any]) -> dict[str, Any]:
    """The info file without its token (the token only stops the board)."""
    return {k: v for k, v in info.items() if k not in ("token", "launch")}


def status(main_checkout: Path, state_dir: Path) -> dict[str, Any]:
    current = running(main_checkout, state_dir)
    return {**_public(current), "running": True} if current else {"running": False}


def stop(main_checkout: Path, state_dir: Path) -> dict[str, Any]:
    """Ask this repository's board to stop, with the token only it and this user can read."""
    current = running(main_checkout, state_dir)
    if not current:
        return {"running": False, "stopped": False}
    request = urllib.request.Request(f"http://127.0.0.1:{int(current['port'])}/stop", data=b"", method="POST",
                                     headers={TOKEN_HEADER: str(current.get("token", ""))})
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            reply.read()  # let the server finish its response before closing the connection
    except OSError as exc:
        raise FactoryError("board_not_stopped", f"the board did not accept the stop: {exc}", EXIT_ERROR) from exc
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _health(current):
        time.sleep(0.1)
    if _health(current):
        raise FactoryError("board_not_stopped", "the board is still answering; try again", EXIT_ERROR)
    (state_dir / INFO_FILE).unlink(missing_ok=True)
    return {"running": False, "stopped": True, "pid": current["pid"]}


def open_board(main_checkout: Path, state_dir: Path, port: int | None) -> tuple[dict[str, Any], list[str]]:
    """Start the board if needed and open it in an Orca browser tab when Orca is running, else (with no
    warning: Orca is optional) in the system browser."""
    info = start(main_checkout, state_dir, port)
    warnings: list[str] = []
    opened: str | None = None
    if orca.ready():
        try:
            orca.run(["tab", "create", "--url", info["url"], "--worktree", f"path:{main_checkout}"])
            opened = "orca"
        except FactoryError as exc:
            warnings.append(f"could not open an Orca tab ({exc.message}); opening the system browser")
    if opened is None:
        opened = "browser" if webbrowser.open(info["url"]) else None
    return {**info, "opened_in": opened}, warnings
