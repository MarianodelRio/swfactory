"""CLI commands for the local kanban board."""

from __future__ import annotations

import argparse
from pathlib import Path

from swfactory.cli.spec import Command, Group, Result, arg, task_context
from swfactory.store import config, paths

PORT = arg("--port", type=int, help="default: board.port in .factory/config.toml")


def board_start(args: argparse.Namespace) -> Result:
    from swfactory.board import daemon

    return daemon.start(paths.main_checkout(), paths.state_dir(), args.port), []


def board_open(args: argparse.Namespace) -> Result:
    from swfactory.board import daemon

    return daemon.open_board(paths.main_checkout(), paths.state_dir(), args.port)


def board_serve(args: argparse.Namespace) -> Result:
    from swfactory.board import server

    main_checkout, state = paths.main_checkout(), paths.state_dir()
    cfg = config.load_config(main_checkout / ".factory" / "config.toml")
    port = cfg["board"]["port"] if args.port is None else args.port
    server.serve(main_checkout, state, port, Path.home())
    return {"stopped": True}, []


def board_status(args: argparse.Namespace) -> Result:
    from swfactory.board import daemon

    return daemon.status(paths.main_checkout(), paths.state_dir()), []


def board_stop(args: argparse.Namespace) -> Result:
    from swfactory.board import daemon

    return daemon.stop(paths.main_checkout(), paths.state_dir()), []


def board_snapshot(args: argparse.Namespace) -> Result:
    from swfactory.board import page

    return page.snapshot(task_context(), Path.home(), Path(args.file).resolve()), []


BOARD = Group(
    name="board",
    help="local kanban board of the tasks",
    commands=(
        Command(
            name="board start",
            help="start the board in the background",
            args=(PORT,),
            handler=board_start,
            examples=((),),
        ),
        Command(
            name="board open",
            help="start it if needed and open it in an Orca tab (or the browser)",
            args=(PORT,),
            handler=board_open,
            examples=((),),
        ),
        Command(
            name="board serve",
            help="serve the board in the foreground",
            args=(PORT,),
            handler=board_serve,
            output="silent",
            examples=((),),
        ),
        Command(
            name="board status",
            help="is the board running, and where",
            handler=board_status,
            examples=((),),
        ),
        Command(
            name="board stop",
            help="stop the board",
            handler=board_stop,
            examples=((),),
        ),
        Command(
            name="board snapshot",
            help="write the board with its data to one HTML file",
            args=(arg("file"),),
            handler=board_snapshot,
            examples=(("f",),),
        ),
    ),
)
