"""CLI commands for supervised agent runs and hook events."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from swfactory.app import reviews, task_launch
from swfactory.cli.spec import Command, Group, Result, arg, state_dir, task_context
from swfactory.store import paths

RUN_ID = arg("run_id", metavar="run", help="run id")


def agent_root() -> Path:
    """Where the runs live: the folder an agent's launcher passed on, else the repository's state."""
    from swfactory.store import runs

    return runs.root_from_env() or state_dir()


def agent_run(args: argparse.Namespace) -> Result:
    from swfactory.supervisor import launcher

    root = paths.state_dir(args.repo) if args.repo else agent_root()
    return {"exit_code": launcher.run_agent(root, args.run, reviews.supervise)}, []


def agent_status(args: argparse.Namespace) -> Result:
    from swfactory.app import run_control

    return run_control.status(agent_root(), args.run_id), []


def agent_reply(args: argparse.Namespace) -> Result:
    from swfactory.app import replies

    return replies.send(agent_root(), task_context, args.run_id, sys.stdin.read(), args.kind, "cli",
                        args.expect_event_at), []


def _launcher_command(run_id: str, action: str, prompt: str | None = None) -> Result:
    from swfactory.app import run_control

    return run_control.command(agent_root(), run_id, action, prompt), []


def agent_event_command(args: argparse.Namespace) -> Result:
    from swfactory.app import agent_events

    agent_events.agent_event(args.event)
    return {}, []


AGENT = Group(
    name="agent",
    help="(internal) run and control the agents swfactory supervises",
    hidden=True,
    commands=(
        Command(
            name="agent run",
            help="(internal) supervise the agent of a run in this terminal",
            args=(
                arg("--run", required=True, help="run id"),
                arg("--repo", type=Path, help="a folder of its repository (default: the current one)"),
            ),
            handler=agent_run,
            output="exit_code",
            examples=(("--run", "r"),),
        ),
        Command(
            name="agent status",
            help="(internal) a run's record and whether it is alive",
            args=(RUN_ID,),
            handler=agent_status,
            examples=(("r",),),
        ),
        Command(
            name="agent stop",
            help="(internal) stop the agent of a run",
            args=(RUN_ID,),
            handler=lambda a: _launcher_command(a.run_id, "stop"),
            examples=(("r",),),
        ),
        Command(
            name="agent open",
            help="(internal) open a terminal again for a run nobody has started",
            args=(RUN_ID,),
            handler=lambda a: task_launch.open_run(a.run_id, task_context()),
            examples=(("r",),),
        ),
        Command(
            name="agent restart",
            help="(internal) resume the agent of a run in its terminal",
            args=(
                RUN_ID,
                arg("--prompt", help="what to tell the agent when it resumes"),
            ),
            handler=lambda a: _launcher_command(a.run_id, "restart", a.prompt),
            examples=(("r",),),
        ),
        Command(
            name="agent reply",
            help="(internal) give the person's text (read from stdin) to a lead or designer that asks or is idle",
            args=(
                RUN_ID,
                arg("--stdin", action="store_true", required=True,
                    help="read the text from stdin (never from an argument, so it stays out of ps)"),
                arg("--kind", choices=("answer", "changes"), default="answer"),
                arg("--expect-event-at", metavar="TIME",
                    help="the run's last_event_at you saw; refuse if the agent moved on since"),
            ),
            handler=agent_reply,
            examples=(("r", "--stdin"),),
        ),
    ),
)

AGENT_EVENT = Command(
    name="agent-event",
    help="(internal) record an agent hook event; reads JSON on stdin",
    hidden=True,
    args=(arg("event", help="the hook's event name, e.g. Stop"),),
    handler=agent_event_command,
    output="silent",
    examples=(("Stop",),),
)
