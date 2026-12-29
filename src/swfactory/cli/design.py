"""CLI commands for registering, showing, critiquing, approving and rejecting designs."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from swfactory.cli.spec import Command, Group, Result, Rule, arg, change_id, state_dir
from swfactory.core.output import (
    EXIT_PRECONDITION,
    Compact,
    FactoryError,
    compact,
    ok_envelope,
    render,
)
from swfactory.store import config, paths
from swfactory.store.state import TaskStore

CHANGE = arg("change", type=change_id)
CHANGE_ID = "CHG-1"


def stdin_is_terminal() -> bool:
    return sys.stdin.isatty()


def _design(data: dict[str, Any]) -> dict[str, Any]:
    """`design show` and `design register`; reserving an id (no tasks yet) is left as it is."""
    if "tasks" not in data:
        return data
    kept: dict[str, Any] = {key: data[key] for key in ("change", "digest", "state", "problems") if key in data}
    kept["tasks"] = [{key: task[key] for key in ("id", "title", "state") if key in task} for task in data["tasks"]]
    if "command_warnings" in data:
        kept["command_warnings"] = data["command_warnings"]
    return kept


def _show_text(data: dict[str, Any]) -> str:
    """`design show` for a person: each command warning is its sentence, not its fields."""
    shown = dict(compact(SHOWN, data))
    if found := shown.get("command_warnings"):
        shown["command_warnings"] = [warning["message"] for warning in found]
    return render(ok_envelope(shown), False)


SHOWN = Compact(_design, ("tasks", "problems", "command_warnings"))


def design_register(args: argparse.Namespace) -> Result:
    from swfactory.app import design, planning

    if args.change is None:
        reserved = design.reserve_change(paths.changes_dir(), args.slug)
        warnings = planning.retire_idea(state_dir(), args.idea, reserved["change"]) if args.idea else []
        return reserved, warnings
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), paths.main_checkout(), "register")
    return design.register(args.change, changes)


def design_show(args: argparse.Namespace) -> Result:
    from swfactory.app import design

    store = TaskStore(state_dir())
    main = paths.main_checkout()
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), main, "show")
    return design.show(args.change, changes, store, main / ".factory" / "changes"), []


def design_critique_start(args: argparse.Namespace) -> Result:
    from swfactory.app import design

    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), paths.main_checkout(), "critique start")
    return design.start_critique(args.change, changes, state_dir(), args.agent), []


def design_critique_result(args: argparse.Namespace) -> Result:
    from swfactory.app import design

    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), paths.main_checkout(), "critique result")
    return design.record_critique(args.change, changes, state_dir(), args.round, args.verdict,
                                  args.blocker, args.notes), []


def design_approve(args: argparse.Namespace) -> Result:
    from swfactory.app import design, planning

    main = paths.main_checkout()
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), main, "approve", fallback_to_main=False)
    seen = args.digest
    if args.message is None:
        if not stdin_is_terminal():
            message = "without --message, approve asks the person to type the id in a terminal"
            raise FactoryError("approval_not_confirmed", message, EXIT_PRECONDITION,
                               next=f"run swfactory design approve {args.change} in a terminal")
        for line in design.approval_warnings(args.change, changes, state_dir()):
            print(line, file=sys.stderr)
        shown = design.show(args.change, changes, TaskStore(state_dir()), main / ".factory" / "changes")
        seen = seen or shown["digest"]  # what was there when asked to type
        print(f"Type {args.change} to approve its current design: ", end="", file=sys.stderr, flush=True)
        message, method = input(), "terminal"
    else:
        message, method = args.message, "chat"
    store = TaskStore(state_dir())
    data, warnings = design.approve(args.change, changes, message, method, main, store, args.confirm_critique, seen)
    return data, warnings + planning.finish_approval(store.root, args.change)


def design_reject(args: argparse.Namespace) -> Result:
    from swfactory.app import design

    main = paths.main_checkout()
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), main, "reject", fallback_to_main=False)
    return design.reject(args.change, changes, args.reason, main, state_dir())


DESIGN = Group(
    name="design",
    help="register, show, approve or reject a change",
    commands=(
        Command(
            name="design register",
            help="reserve an id, or validate a design",
            args=(
                arg("change", nargs="?", type=change_id, help="omit to reserve the next id"),
                arg("--slug", help="when reserving: 2-4 kebab-case words for the folder name"),
                arg("--idea", help="when reserving: the board idea (I-N) this change comes from; it is retired"),
            ),
            rules=(
                Rule(lambda a: a.idea and a.change,
                     "design register --idea only goes with reserving a new change (no id)"),
                Rule(lambda a: a.slug and a.change,
                     "design register --slug only goes with reserving a new change (no id)"),
            ),
            handler=design_register,
            compact=SHOWN,
            examples=((), (CHANGE_ID,)),
        ),
        Command(
            name="design show",
            help="show a change",
            args=(CHANGE,),
            handler=design_show,
            compact=SHOWN,
            markdown=_show_text,
            markdown_unless_full=True,
            examples=((CHANGE_ID,),),
        ),
        Command(
            name="design approve",
            help="approve a change (base branch only)",
            args=(
                CHANGE,
                arg("--message", help="the person's literal approval message"),
                arg("--digest", help="the digest of the design the person saw (`design show`); refused if it moved"),
                arg("--confirm-critique", action="store_true",
                    help="approve although the critical review is running, has blockers or saw another version"),
            ),
            handler=design_approve,
            compact=Compact(payload=("tasks", "command_warnings")),
            examples=((CHANGE_ID,),),
        ),
        Group(
            name="design critique",
            help="record the critical review of a design",
            commands=(
                Command(
                    name="design critique start",
                    help="the critical review of the design begins",
                    args=(
                        CHANGE,
                        arg("--agent", choices=config.AGENT_NAMES, help="who reviews"),
                    ),
                    handler=design_critique_start,
                    examples=((CHANGE_ID,),),
                ),
                Command(
                    name="design critique result",
                    help="what the critical review found",
                    args=(
                        CHANGE,
                        arg("--round", help="default: the latest round (C1, C2...)"),
                        arg("--verdict", required=True, choices=("pass", "blockers")),
                        arg("--blocker", action="append", default=[], help="an open blocker; repeat it"),
                        arg("--notes"),
                    ),
                    handler=design_critique_result,
                    examples=((CHANGE_ID, "--verdict", "pass"),),
                ),
            ),
        ),
        Command(
            name="design reject",
            help="reject a change",
            args=(
                CHANGE,
                arg("--reason", required=True),
            ),
            handler=design_reject,
            compact=Compact(payload=("tasks",)),
            examples=((CHANGE_ID, "--reason", "r"),),
        ),
    ),
)
