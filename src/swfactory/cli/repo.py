"""CLI commands for repository-level checks, status, sync, memory, and self-improvement."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from swfactory.cli.spec import TASK_ID, Command, Group, Result, Rule, arg, state_dir, task_context, task_ids
from swfactory.core.output import Compact, compact_checks
from swfactory.store import paths
from swfactory.store.state import TaskStore


def _status(data: dict[str, Any]) -> dict[str, Any]:
    from swfactory.app.task import status as task_status

    return task_status.compact_status(data)


def _status_markdown(data: dict[str, Any]) -> str:
    from swfactory.app.task import status as task_status

    return task_status.status_markdown(data)


def _improve_extract(data: dict[str, Any]) -> dict[str, Any]:
    from swfactory.app.improve import improve

    return improve.compact_extract(data)


def memory_check(args: argparse.Namespace) -> Result:
    from swfactory.app import memory

    return memory.check_repo(paths.repo_root()), []


def improve_extract(args: argparse.Namespace) -> Result:
    from swfactory.app.improve import improve

    main = paths.main_checkout()
    since, until = improve.window(args.since, args.until, main)
    return improve.extract(args.tasks or [], TaskStore(state_dir()), Path.home(), since, until, main,
                           all_tasks=args.all), []


def improve_audit(args: argparse.Namespace) -> Result:
    from swfactory.app.improve import improve

    return (improve.audit_installed(paths.repo_root()) if args.installed else improve.audit()), []


MEMORY = Group(
    name="memory",
    help="project memory maintenance",
    commands=(
        Command(
            name="memory check",
            help="check AGENTS.md, decisions and links",
            handler=memory_check,
            compact=Compact(payload=("findings",)),
            examples=((),),
        ),
    ),
)

IMPROVE = Group(
    name="improve",
    help="evidence for improving swfactory itself",
    commands=(
        Command(
            name="improve extract",
            help="deterministic facts from task state and agent sessions",
            args=(
                arg("--tasks", type=task_ids, metavar="CHG-N.M,...", help="comma-separated task ids"),
                arg("--since", metavar="DATE|COMMIT",
                    help="every task and main-checkout session from a date or a commit's date on "
                         "(UTC unless an offset is given)"),
                arg("--until", metavar="DATE|COMMIT",
                    help="with --since, up to this date or commit (UTC unless an offset is given)"),
                arg("--all", action="store_true",
                    help="every recorded task and its full event span for the main checkout"),
            ),
            rules=(
                Rule(lambda a: a.all and (a.tasks is not None or a.since is not None or a.until is not None),
                     "--all cannot be combined with --tasks, --since or --until"),
                Rule(lambda a: not a.all and a.tasks is None and a.since is None,
                     "improve extract needs --tasks, --since or --all"),
                Rule(lambda a: a.until is not None and a.since is None,
                     "--until needs --since"),
            ),
            handler=improve_extract,
            compact=Compact(_improve_extract, ("tasks", "repo", "coverage_summary", "window")),
            examples=(("--tasks", TASK_ID), ("--all",)),
        ),
        Command(
            name="improve audit",
            help="check swfactory's own shipped skills",
            args=(
                arg("--installed", action="store_true",
                    help="check the skills installed in this repository (drifted, customized, "
                         "missing, unknown) and list their rule lines"),
            ),
            handler=improve_audit,
            compact=Compact(payload=("findings", "installed", "rules")),
            examples=((), ("--installed",)),
        ),
    ),
)

def status_command(args: argparse.Namespace) -> Result:
    from swfactory.app.task import status as task_status

    return task_status.status(task_context(), full=args.full)


def sync_command(_: argparse.Namespace) -> Result:
    from swfactory.app.task import branch as task_branch

    return task_branch.sync_command(task_context())


def check_command(_: argparse.Namespace) -> Result:
    from swfactory.app.task import execution as task_execution

    return task_execution.run_checks(paths.repo_root(), task_context())


STATUS = Command(
    name="status",
    help="summary of changes and tasks",
    handler=status_command,
    compact=Compact(_status, ("tasks", "changes")),
    markdown=_status_markdown,
    markdown_unless_full=True,
    examples=((),),
)

SYNC = Command(
    name="sync",
    help="fetch origin and bring the base branch up to date",
    handler=sync_command,
    examples=((),),
)

CHECK = Command(
    name="check",
    help="run the project checks here (for a quick change; nothing is recorded)",
    handler=check_command,
    compact=Compact(compact_checks, ("checks",)),
    examples=((),),
)
