"""CLI commands for loose ideas to design later."""

from __future__ import annotations

import argparse
import os

from swfactory.cli.spec import Command, Group, Result, Rule, arg, state_dir, task_context, task_id
from swfactory.core.output import Compact
from swfactory.domain import design_model
from swfactory.store import config, runs

IDEA_ID = arg("idea")


def idea_list(_: argparse.Namespace) -> Result:
    from swfactory.app.design import planning

    return {"ideas": planning.read(state_dir())["ideas"]}, []


def idea_add(args: argparse.Namespace) -> Result:
    from swfactory.app.design import planning

    return planning.add_idea(state_dir(), args.text, args.title, from_task=args.from_task, file=args.file,
                             run_id=os.environ.get(runs.RUN_VARIABLE))


def idea_design(args: argparse.Namespace) -> Result:
    from swfactory.app.design import planning

    return planning.design_idea(args.idea, args.agent, task_context())


IDEA = Group(
    name="idea",
    help="loose ideas to design later",
    commands=(
        Command(
            name="idea list",
            help="list ideas",
            handler=idea_list,
            compact=Compact(payload=("ideas",)),
            examples=((),),
        ),
        Command(
            name="idea add",
            help="save an idea",
            args=(
                arg("text", help=f"what and why (max {design_model.IDEA_MAX} characters)"),
                arg("--title", help=f"short one-line title (max {design_model.IDEA_TITLE_MAX} characters, no task ids "
                                    "or file paths); required with --from"),
                arg("--from", dest="from_task", type=task_id, help="task (CHG-N.M) where this idea came up"),
                arg("--file", help="optional file or file:line where it was found"),
            ),
            handler=idea_add,
            rules=(Rule(lambda a: a.from_task is not None and not (a.title or "").strip(),
                        "swfactory idea add: --from needs --title (a short headline) besides the text"),),
            examples=(("x",), ("The details", "--title", "A headline", "--from", "CHG-1.1")),
        ),
        Command(
            name="idea design",
            help="start designing an idea with an agent",
            args=(
                IDEA_ID,
                arg("--agent", choices=config.AGENT_NAMES, help="default: agents.lead in the config"),
            ),
            handler=idea_design,
            examples=(("I-1",),),
        ),
    ),
)
