"""CLI commands for short records of quick changes."""

from __future__ import annotations

from swfactory.app import quick
from swfactory.cli.spec import Command, Group, OneOf, arg, state_dir, task_context
from swfactory.core.output import Compact, compact_checks
from swfactory.store import paths

QUICK_ID = arg("id")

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
            handler=lambda a: quick.start(a.what, paths.repo_root(), task_context(), idea_id=a.idea),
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
            handler=lambda a: (
                quick.proof_passes(a.id, paths.repo_root(), task_context())
                if a.passes
                else quick.proof_fails(a.id, a.fails, paths.repo_root(), task_context())
            ),
            compact=Compact(payload=("output",)),
            examples=(("Q-1", "--passes"), ("Q-1", "--fails", "pytest")),
        ),
        Command(
            name="quick check",
            help="run project checks and suggest review if risky",
            args=(QUICK_ID,),
            handler=lambda a: quick.check(a.id, paths.repo_root(), task_context()),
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
            handler=lambda a: quick.finish(
                a.id, a.why, a.review == "passed", a.pr, paths.repo_root(), task_context()
            ),
            examples=(("Q-1", "--why", "w"),),
        ),
        Command(
            name="quick drop",
            help="drop a quick change",
            args=(QUICK_ID,),
            handler=lambda a: quick.drop(a.id, task_context()),
            examples=(("Q-1",),),
        ),
        Command(
            name="quick list",
            help="list quick changes, newest first",
            handler=lambda a: quick.list_entries(state_dir(), full=a.full),
            compact=Compact(payload=("quick",)),
            examples=((),),
        ),
    ),
)
