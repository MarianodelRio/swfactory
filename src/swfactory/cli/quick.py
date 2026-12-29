"""CLI commands for short records of quick changes."""

from __future__ import annotations

import argparse

from swfactory.cli.spec import Command, Group, OneOf, Result, arg, state_dir, task_context
from swfactory.core.output import Compact, compact_checks

QUICK_ID = arg("id")

def quick_start(args: argparse.Namespace) -> Result:
    from swfactory.app.quick import quick

    return quick.start(args.what, task_context(), idea_id=args.idea)


def quick_proof(args: argparse.Namespace) -> Result:
    from swfactory.app.quick import quick

    return (
        quick.proof_passes(args.id, task_context())
        if args.passes
        else quick.proof_fails(args.id, args.fails, task_context())
    )


def quick_check(args: argparse.Namespace) -> Result:
    from swfactory.app.quick import quick

    return quick.check(args.id, task_context())


def quick_finish(args: argparse.Namespace) -> Result:
    from swfactory.app.quick import quick

    return quick.finish(args.id, args.why, args.review == "passed", args.pr, task_context())


def quick_drop(args: argparse.Namespace) -> Result:
    from swfactory.app.quick import quick

    return quick.drop(args.id, task_context())


def quick_list(args: argparse.Namespace) -> Result:
    from swfactory.app.quick import quick

    return quick.list_entries(state_dir(), full=args.full)


QUICK = Group(
    name="quick",
    help="short record for quick changes",
    commands=(
        Command(
            name="quick start",
            help="start a quick change record",
            args=(
                arg("what"),
                arg("--idea", help="the board idea (I-N) this change comes from; it is retired"),
            ),
            handler=quick_start,
            examples=(("x",),),
        ),
        Command(
            name="quick proof",
            help="record a failing-then-passing proof for a bug fix",
            args=(
                QUICK_ID,
                OneOf(
                    (
                        arg("--fails", metavar="COMMAND", help="command that must fail now"),
                        arg("--passes", action="store_true", help="re-run the recorded command; it must pass"),
                    ),
                    required=True,
                ),
            ),
            handler=quick_proof,
            compact=Compact(payload=("output",)),
            examples=(("Q-1", "--passes"), ("Q-1", "--fails", "pytest")),
        ),
        Command(
            name="quick check",
            help="run project checks and suggest review if risky",
            args=(QUICK_ID,),
            handler=quick_check,
            compact=Compact(compact_checks, ("checks", "suggest_review")),
            examples=(("Q-1",),),
        ),
        Command(
            name="quick finish",
            help="finish a quick change",
            args=(
                QUICK_ID,
                arg("--why", required=True, help="one sentence explaining why"),
                arg("--review", choices=["passed"], help="mark review as passed"),
                arg("--pr", type=int, help="pull request number"),
            ),
            handler=quick_finish,
            examples=(("Q-1", "--why", "w"),),
        ),
        Command(
            name="quick drop",
            help="drop a quick change",
            args=(QUICK_ID,),
            handler=quick_drop,
            examples=(("Q-1",),),
        ),
        Command(
            name="quick list",
            help="list quick changes, newest first",
            handler=quick_list,
            compact=Compact(payload=("quick",)),
            examples=((),),
        ),
    ),
)
