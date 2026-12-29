"""`board start` / `board serve` when the configured port is busy (#503)."""

import socket
from pathlib import Path

from conftest import cli
from test_board import free_port, home, working  # noqa: F401 (home and working are fixtures)

from swfactory.board import daemon


def _set_board_port(root: Path, port: int) -> None:
    cfg_path = root / ".factory" / "config.toml"
    existing = cfg_path.read_text(encoding="utf-8") if cfg_path.exists() else ""
    cfg_path.write_text(existing + f"\n[board]\nport = {port}\n", encoding="utf-8")


def test_start_picks_a_free_port_when_configured_port_is_busy(working, home, capsys):  # noqa: F811
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        busy_port = busy.getsockname()[1]
        _set_board_port(working.root, busy_port)
        _, out = cli(capsys, "board", "start")
        try:
            data = out["data"]
            assert data["started"] is True
            assert data["port"] != busy_port and data["port"] > 0
            assert data["url"] == f"http://127.0.0.1:{data['port']}/"
            info = daemon.read_info(working.root / ".factory" / "state")
            assert info["port"] == data["port"] and info["url"] == data["url"]
        finally:
            cli(capsys, "board", "stop")


def test_start_with_explicit_port_zero_or_port_number(working, home, capsys):  # noqa: F811
    explicit = free_port()
    _, out = cli(capsys, "board", "start", "--port", str(explicit))
    try:
        assert out["data"]["port"] == explicit
        assert out["data"]["url"] == f"http://127.0.0.1:{explicit}/"
    finally:
        cli(capsys, "board", "stop")

    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        busy_port = busy.getsockname()[1]
        _set_board_port(working.root, busy_port)
        _, out = cli(capsys, "board", "start", "--port", "0")
        try:
            assert out["data"]["port"] != busy_port and out["data"]["port"] > 0
            assert out["data"]["url"] == f"http://127.0.0.1:{out['data']['port']}/"
        finally:
            cli(capsys, "board", "stop")
