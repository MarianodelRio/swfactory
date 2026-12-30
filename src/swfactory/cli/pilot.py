"""CLI commands for Pilot mode (`swfactory pilot ...`)."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, Any

from swfactory.cli.spec import Command, Group, Result, arg, task_context, task_id

if TYPE_CHECKING:
    from swfactory.app.task_context import Context
from swfactory.core.output import Compact
from swfactory.domain.pilot import DEFAULT_QUOTA_THRESHOLD
from swfactory.store import paths


def _status_markdown(data: dict[str, Any]) -> str:
    mode = data.get("mode", "copilot")
    paused = " (paused)" if data.get("paused") else ""
    max_running = data.get("max_running", 2)
    source = data.get("max_running_source", "config")
    running = data.get("running", 0)
    engine = data.get("engine") or {}
    merges = data.get("merge_requests") or []
    if mode == "copilot" and not merges:
        off = ("Autopilot is off (Copilot: you start tasks and ask to merge). "
               "Turn it on: swfactory pilot mode autopilot --confirm")
        return f"{off}\nError: {engine['error']}" if engine.get("error") else off
    if engine.get("running"):
        eng_text = f"running, checked {engine.get('last_tick_at') or '-'}"
    else:
        eng_text = "NOT running: the board is stopped (swfactory pilot continue starts it)"
    if engine.get("error"):
        eng_text += f"; error: {engine['error']}"
    nxt = (data.get("next") or {}).get("text") or "-"
    where = "config" if source == "config" else "set here"
    lines = [
        f"Pilot: {mode}{paused} · {running} running of {max_running} ({where}) · "
        f"no new starts above {data.get('quota_threshold', DEFAULT_QUOTA_THRESHOLD)} % quota",
        f"Engine: {eng_text}",
        f"Next: {nxt}",
    ]
    if merges:
        lines.append(f"Merge requested: {', '.join(merges)}")
    held = data.get("held") or []
    if held:
        lines.append("Held:")
        for item in held:
            lines.append(f"  - {item.get('task')}: {item.get('action')} failed ({item.get('error')})")
    recent = data.get("recent") or []
    if recent:
        lines.append(f"Recent ({len(recent)}):")
        for entry in recent:
            lines.append(f"  - {entry.get('at', '-')} [{entry.get('outcome', '-')}] {entry.get('text', '-')}")
    return "\n".join(lines)


def pilot_status(args: argparse.Namespace) -> Result:
    from swfactory.app.pilot import pilot as app_pilot

    return app_pilot.status(task_context(), full=args.full)


def pilot_mode(args: argparse.Namespace) -> Result:
    from swfactory.app.pilot import pilot as app_pilot
    from swfactory.board import daemon

    ctx = task_context()
    data, warnings = app_pilot.set_mode(
        ctx, args.mode, max_running=args.max, confirm=bool(args.confirm), changed_by="cli",
    )
    if args.mode == "autopilot":
        board = daemon.start(paths.main_checkout(), ctx.store.root, None)
        data = {**data, "board": board, "paused": _paused(ctx),
                "message": "Autopilot is on: it starts, resumes, fixes CI and merges tasks while the board runs."}
        if data["paused"]:
            data["message"] = "Autopilot is on and starts paused with the board: " + RESUME_HINT
    else:
        data = {**data, "message": "Copilot: you start tasks and ask to merge."}
    return data, warnings


def _message(data: dict[str, Any]) -> str:
    return str(data.get("message") or ("Paused: nothing new starts; agents keep working." if data.get("paused")
                                       else f"Pilot: {data.get('mode')}"))


def pilot_pause(args: argparse.Namespace) -> Result:
    from swfactory.app.pilot import pilot as app_pilot

    return app_pilot.set_paused(task_context(), True, changed_by="cli")


def pilot_continue(args: argparse.Namespace) -> Result:
    from swfactory.app.pilot import pilot as app_pilot
    from swfactory.board import daemon

    ctx = task_context()
    data, warnings = app_pilot.set_paused(ctx, False, changed_by="cli")
    if data.get("mode", "copilot") != "copilot":
        board = daemon.start(paths.main_checkout(), ctx.store.root, None)
        paused = _paused(ctx)  # a board that has just started pauses Autopilot (#511)
        data = {**data, "board": board, "paused": paused,
                "message": "The board started and Autopilot starts paused: " + RESUME_HINT if paused
                else "Pilot continues."}
    return data, warnings


RESUME_HINT = "press Resume on the board or run `swfactory pilot continue`."


def _paused(ctx: Context) -> bool:
    from swfactory.store import pilot as store_pilot

    return bool(store_pilot.load(ctx.store.root)[0]["paused"])


def pilot_retry(args: argparse.Namespace) -> Result:
    from swfactory.app.pilot import pilot as app_pilot

    return app_pilot.retry(task_context(), args.task, changed_by="cli")


def _retry_message(data: dict[str, Any]) -> str:
    if data.get("retried"):
        return f"Pilot will try {data['task']} again."
    return f"{data.get('task')} was not set aside."


PILOT = Group(
    name="pilot",
    help="the mode: who starts tasks and who merges them",
    commands=(
        Command(
            name="pilot status",
            help="show the mode, engine liveness, next action, and recent decisions",
            handler=pilot_status,
            compact=Compact(payload=("recent", "held")),
            markdown=_status_markdown,
            markdown_unless_full=True,
            examples=((),),
        ),
        Command(
            name="pilot mode",
            help="switch between copilot and autopilot (autopilot starts the board daemon without a browser)",
            args=(
                arg("mode", choices=("copilot", "autopilot"),
                    help="copilot (you start and ask to merge) or autopilot (starts, fixes CI and merges)"),
                arg("--max", type=int, metavar="N", help="override [pilot] max_running (1..10)"),
                arg("--confirm", action="store_true", help="confirm turning on autopilot (merges on its own)"),
            ),
            handler=pilot_mode,
            markdown=_message,
            examples=(("copilot",), ("autopilot", "--confirm", "--max", "2")),
        ),
        Command(
            name="pilot pause",
            help="pause Pilot without stopping running agents (works with the board down)",
            handler=pilot_pause,
            markdown=_message,
            examples=((),),
        ),
        Command(
            name="pilot continue",
            help="continue Pilot after a pause (starts the board if needed)",
            handler=pilot_continue,
            markdown=_message,
            examples=((),),
        ),
        Command(
            name="pilot retry",
            help="try again a task that Pilot set aside",
            args=(arg("task", type=task_id, help="task id, e.g. CHG-0001-01"),),
            handler=pilot_retry,
            markdown=_retry_message,
            examples=(("CHG-0001-01",),),
        ),
    ),
)
