"""CLI commands for exclusive locks on shared declared environments."""

from __future__ import annotations

import argparse

from swfactory.cli.spec import TASK_ID, Command, Group, Result, Rule, arg, state_dir, task_id
from swfactory.store.locks import DEFAULT_TTL_SECONDS

ENVIRONMENT = arg("environment", help="the [[environments]] name")
TASK_FLAG = arg("--task", required=True, type=task_id)


def env_lock(args: argparse.Namespace) -> Result:
    from swfactory.app import env as app_env

    return app_env.lock(state_dir(), args.environment, args.task, args.ttl)


def env_unlock(args: argparse.Namespace) -> Result:
    from swfactory.app import env as app_env

    return app_env.unlock(state_dir(), args.environment, args.task)


def env_heartbeat(args: argparse.Namespace) -> Result:
    from swfactory.app import env as app_env

    return app_env.heartbeat(state_dir(), args.environment, args.task)


def env_status(args: argparse.Namespace) -> Result:
    from swfactory.app import env as app_env

    return app_env.status(state_dir(), args.environment)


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
                arg("--ttl", type=int, default=DEFAULT_TTL_SECONDS, metavar="SECONDS",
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
            handler=env_status,
            examples=(("e",),),
        ),
    ),
)
