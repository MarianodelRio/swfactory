"""CLI commands for installing skills, diagnosing, reporting, listing models, and initializing repositories."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from swfactory.cli.spec import Command, OneOf, Result, Rule, arg
from swfactory.core.output import ALL, Compact
from swfactory.store import config, paths

_PLAN_LISTS = (
    "create", "modify", "delete", "respect", "migrate", "detected_adr_location",
    "agent_settings", "customized", "config", "obsolete", "orca", "workspaces", "warnings", "languages",
    "trust", "permissions",
)


def _without_diffs(data: dict[str, Any]) -> dict[str, Any]:
    """`init`: the plan without the diffs. The plan id was computed from the full plan."""
    return {
        key: [{k: v for k, v in item.items() if k != "diff"} if isinstance(item, dict) else item
              for item in value] if isinstance(value, list) else value
        for key, value in data.items()
    }


def install_skill_command(args: argparse.Namespace) -> Result:
    from swfactory.app.init import init

    return init.install_skill(Path.home()), []


def doctor_command(args: argparse.Namespace) -> Result:
    from swfactory.app.init import init

    return init.doctor(paths.repo_root(), paths.main_checkout()), []


def _doctor_markdown(data: dict[str, Any]) -> str:
    from swfactory.core.output import compact, ok_envelope, render

    shown = compact(DOCTOR.compact, data)
    hint = shown.get("setup_hint")
    body = {k: v for k, v in shown.items() if k != "setup_hint"}
    text = render(ok_envelope(body, []), as_json=False)
    return f"{text}\nsetup: suggest `{hint}`" if hint else text


def report_command(args: argparse.Namespace) -> Result:
    from swfactory.app import report

    return report.build(Path.cwd()), []


def report_markdown(data: dict[str, Any]) -> str:
    from swfactory.app import report

    return report.markdown(data)


def models_command(args: argparse.Namespace) -> Result:
    from swfactory.app.agents import models

    return models.list_models(Path.home(), args.agent)


def init_command(args: argparse.Namespace) -> Result:
    from swfactory.app.init import init, trial

    if args.restore:
        return init.restore(paths.repo_root(), paths.state_dir(), args.restore), []
    if args.trial:
        return trial.run_trial(paths.repo_root(), paths.main_checkout(), args.timeout_minutes)
    deletes = list(zip(args.delete, args.reason, strict=True))
    if args.plan:
        return init.build_plan(paths.repo_root(), paths.main_checkout(), deletes).data(), []
    return init.apply_init(paths.repo_root(), paths.main_checkout(), paths.state_dir(), args.apply, deletes,
                           args.exclude)


INSTALL_SKILL = Command(
    name="install-skill",
    help="install /factory-init for this user (once per machine)",
    handler=install_skill_command,
    examples=((),),
)

DOCTOR = Command(
    name="doctor",
    help="analyze the repository without changing it",
    handler=doctor_command,
    compact=Compact(("problems", "warnings", "factory", "checks", "setup_hint"), ("problems", "warnings")),
    markdown=_doctor_markdown,
    markdown_unless_full=True,
    examples=((),),
)

REPORT = Command(
    name="report",
    help="a redacted block to paste into a bug report (not doctor)",
    handler=report_command,
    compact=Compact(payload=(ALL,)),
    markdown=report_markdown,
    examples=((),),
)

MODELS = Command(
    name="models",
    help="the models in Orca's catalog, per agent",
    args=(arg("--agent", choices=config.AGENT_NAMES),),
    handler=models_command,
    compact=Compact(payload=(ALL,)),
    examples=((), ("--agent", config.AGENT_NAMES[0])),
)

INIT = Command(
    name="init",
    help="prepare the repository for the Factory",
    args=(
        OneOf(
            (
                arg("--plan", action="store_true", help="show the plan without applying it"),
                arg("--apply", metavar="PLAN_ID", help="apply exactly the confirmed plan"),
                arg("--restore", metavar="BACKUP", help="restore a backup"),
                arg("--trial", action="store_true",
                    help="try the setup and the checks in a throwaway workspace"),
            ),
            required=True,
        ),
        arg("--timeout-minutes", type=int, metavar="N",
            help="with --trial: the limit of each check, instead of the configured one"),
        arg("--delete", action="append", default=[], metavar="PATH", help="also delete this file"),
        arg("--reason", action="append", default=[], help="reason for each --delete"),
        arg("--exclude", action="append", default=[], metavar="PATH", help="leave this item out"),
    ),
    rules=(
        Rule(lambda a: len(a.delete) != len(a.reason), "swfactory init: each --delete needs its --reason"),
        Rule(lambda a: a.timeout_minutes is not None and not a.trial,
             "swfactory init: --timeout-minutes only goes with --trial"),
        Rule(lambda a: a.timeout_minutes is not None and a.timeout_minutes < 1,
             "swfactory init: --timeout-minutes must be a positive integer"),
    ),
    handler=init_command,
    compact=Compact(_without_diffs, _PLAN_LISTS),
    examples=(("--plan",),),
)
