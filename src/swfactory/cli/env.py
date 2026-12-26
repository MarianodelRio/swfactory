"""CLI commands for exclusive locks on shared declared environments."""

from __future__ import annotations

import argparse

from swfactory.cli.spec import TASK_ID, Command, Group, Result, Rule, arg, state_dir, task_id
from swfactory.core.output import EXIT_CONFLICT, FactoryError
from swfactory.store import locks

ENVIRONMENT = arg("environment", help="the [[environments]] name")
TASK_FLAG = arg("--task", required=True, type=task_id)


def env_lock(args: argparse.Namespace) -> Result:
    root = state_dir()
    if not locks.acquire(root, args.environment, args.task, args.ttl):
        held = locks.status(root, args.environment) or {}
        message = f"{args.environment} is locked by {held.get('holder_task_id')} (heartbeat {held.get('heartbeat_at')})"
        raise FactoryError("environment_locked", message, EXIT_CONFLICT,
                           next=f"retry later with growing waits for up to 30 minutes (swfactory env status "
                                f"{args.environment} says who holds it), then block the task")
    return {"environment": args.environment, "acquired": True, "lock": locks.status(root, args.environment)}, []


def env_unlock(args: argparse.Namespace) -> Result:
    released = locks.release(state_dir(), args.environment, args.task)
    warnings = [] if released else [f"{args.task} does not hold {args.environment}; nothing released"]
    return {"environment": args.environment, "released": released}, warnings


def env_heartbeat(args: argparse.Namespace) -> Result:
    root = state_dir()
    if not locks.heartbeat(root, args.environment, args.task):
        raise FactoryError("not_lock_holder", f"{args.task} does not hold {args.environment}", EXIT_CONFLICT,
                           next=f"swfactory env lock {args.environment} --task {args.task}")
    return {"environment": args.environment, "lock": locks.status(root, args.environment)}, []


ENV = Group(
    name="env",
    help="exclusive locks on shared declared environments",
    commands=(
        Command(
            name="env lock",
            help="take an environment's lock for a task (fails if another task holds it)",
            args=(
                ENVIRONMENT,
                TASK_FLAG,
                arg("--ttl", type=int, default=locks.DEFAULT_TTL_SECONDS, metavar="SECONDS",
                    help="stale after this long without a heartbeat (default: %(default)s)"),
            ),
            rules=(Rule(lambda a: a.ttl <= 0, "env lock --ttl must be a positive number of seconds"),),
            handler=env_lock,
            examples=(("e", "--task", TASK_ID),),
        ),
        Command(
            name="env unlock",
            help="release the lock if the task holds it",
            args=(ENVIRONMENT, TASK_FLAG),
            handler=env_unlock,
            examples=(("e", "--task", TASK_ID),),
        ),
        Command(
            name="env heartbeat",
            help="keep the task's lock fresh while it works",
            args=(ENVIRONMENT, TASK_FLAG),
            handler=env_heartbeat,
            examples=(("e", "--task", TASK_ID),),
        ),
        Command(
            name="env status",
            help="who holds an environment's lock, if anyone",
            args=(ENVIRONMENT,),
            handler=lambda a: ({"environment": a.environment,
                                "lock": locks.status(state_dir(), a.environment)}, []),
            examples=(("e",),),
        ),
    ),
)
