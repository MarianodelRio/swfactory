"""CLI commands for loose ideas to design later."""

from __future__ import annotations

from swfactory.app import planning
from swfactory.cli.spec import Command, Group, arg, state_dir, task_context, task_id
from swfactory.core.output import Compact
from swfactory.store import config

IDEA_ID = arg("idea")


IDEA = Group(
    name="idea",
    help="loose ideas to design later",
    commands=(
        Command(
            name="idea list",
            help="list ideas",
            handler=lambda _: ({"ideas": planning.read(state_dir())["ideas"]}, []),
            compact=Compact(payload=("ideas",)),
            examples=((),),
        ),
        Command(
            name="idea add",
            help="save an idea",
            args=(
                arg("text"),
                arg("--title", help="optional short one-line title"),
                arg("--from", dest="from_task", type=task_id, help="task (CHG-N.M) where this idea came up"),
                arg("--file", help="optional file or file:line where it was found"),
            ),
            handler=lambda a: planning.add_idea(state_dir(), a.text, a.title, from_task=a.from_task, file=a.file),
            examples=(("x",),),
        ),
        Command(
            name="idea edit",
            help="edit an idea's title or text",
            args=(
                IDEA_ID,
                arg("--title", help="new short one-line title (empty to clear)"),
                arg("--text", help="new description text"),
            ),
            handler=lambda a: planning.edit_idea(state_dir(), a.idea, text=a.text, title=a.title),
            examples=(("I-1",),),
        ),
        Command(
            name="idea drop",
            help="delete an idea",
            args=(IDEA_ID,),
            handler=lambda a: planning.drop_idea(state_dir(), a.idea),
            examples=(("I-1",),),
        ),
        Command(
            name="idea design",
            help="start designing an idea with an agent",
            args=(
                IDEA_ID,
                arg("--agent", choices=config.AGENT_NAMES, help="default: agents.lead in the config"),
            ),
            handler=lambda a: planning.design_idea(a.idea, a.agent, task_context()),
            examples=(("I-1",),),
        ),
    ),
)
