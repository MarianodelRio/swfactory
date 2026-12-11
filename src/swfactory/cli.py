"""`swfactory` command line: argparse subcommands, output and exit codes. No logic lives here."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

from swfactory import (
    __version__,
    board,
    config,
    design,
    improve,
    init,
    limits,
    locks,
    memory,
    models,
    paths,
    planning,
    report,
    reviews,
    sessions,
    tasks,
    trial,
)
from swfactory.output import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_PRECONDITION,
    EXIT_USAGE,
    FactoryError,
    compact,
    error_envelope,
    ok_envelope,
    render,
)
from swfactory.state import TaskStore

Result = tuple[dict[str, Any], list[str]]
Handler = Callable[[argparse.Namespace], Result]


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(f"{self.prog}: {message}")


def change_id(value: str) -> str:
    value = design.full_id(value)
    if not design.CHANGE_ID.match(value):
        raise argparse.ArgumentTypeError(f"'{value}' is not a change id (CHG-N)")
    return value


def task_id(value: str) -> str:
    return design.full_id(value)


def task_ids(value: str) -> list[str]:
    return [task_id(part) for part in value.split(",") if part.strip()]


def design_register(args: argparse.Namespace) -> Result:
    if args.change is None:
        reserved = design.reserve_change(paths.changes_dir(), args.slug)
        warnings = planning.retire_idea(paths.state_dir(), args.idea, reserved["change"]) if args.idea else []
        return reserved, warnings
    return design.register(args.change, paths.changes_dir())


def design_show(args: argparse.Namespace) -> Result:
    store = TaskStore(paths.state_dir())
    return design.show(args.change, paths.changes_dir(), store, paths.main_checkout() / ".factory" / "changes"), []


def stdin_is_terminal() -> bool:
    return sys.stdin.isatty()


def design_approve(args: argparse.Namespace) -> Result:
    if args.message is None:
        if not stdin_is_terminal():
            message = "without --message, approve asks the person to type the id in a terminal"
            raise FactoryError("approval_not_confirmed", message, EXIT_PRECONDITION)
        print(f"Type {args.change} to approve its current design: ", end="", file=sys.stderr, flush=True)
        message, method = input(), "terminal"
    else:
        message, method = args.message, "chat"
    store = TaskStore(paths.state_dir())
    return design.approve(args.change, paths.changes_dir(), message, method, paths.main_checkout(), store)


def design_reject(args: argparse.Namespace) -> Result:
    return design.reject(args.change, paths.changes_dir(), args.reason, paths.main_checkout(), paths.state_dir())


def idea_list(args: argparse.Namespace) -> Result:
    return {"ideas": planning.read(paths.state_dir())["ideas"]}, []


def idea_add(args: argparse.Namespace) -> Result:
    return planning.add_idea(paths.state_dir(), args.text)


def idea_drop(args: argparse.Namespace) -> Result:
    return planning.drop_idea(paths.state_dir(), args.idea)


def idea_design(args: argparse.Namespace) -> Result:
    return planning.design_idea(args.idea, args.agent, args.model, args.effort, task_context())


def design_group(args: argparse.Namespace) -> Result:
    return planning.set_group(args.change, None if args.clear else args.name, task_context())


def task_todo(args: argparse.Namespace) -> Result:
    return planning.set_todo(args.task, args.remove, task_context())


def task_context() -> tasks.Context:
    return tasks.Context(paths.main_checkout(), TaskStore(paths.state_dir()))


def task_list(args: argparse.Namespace) -> Result:
    return tasks.list_tasks(task_context(), observe=args.full), []


def task_show(args: argparse.Namespace) -> Result:
    show = tasks.show_task if args.full else tasks.brief_task
    return show(args.task, task_context()), []


def task_update(args: argparse.Namespace) -> Result:
    return tasks.update(args.task, task_context())


def task_claim(args: argparse.Namespace) -> Result:
    return tasks.claim(args.task, task_context())


def task_launch(args: argparse.Namespace) -> Result:
    return tasks.launch(args.task, args.agent, args.reviewer, args.model, args.effort, task_context(),
                        args.reviewer_model, args.reviewer_effort)


def task_checkpoint(args: argparse.Namespace) -> Result:
    return tasks.checkpoint(args.task, args.done, args.next, task_context())


def task_note(args: argparse.Namespace) -> Result:
    return tasks.note(args.task, args.text, args.pause, task_context())


def task_block(args: argparse.Namespace) -> Result:
    return tasks.block(args.task, args.reason, task_context())


def task_unblock(args: argparse.Namespace) -> Result:
    return tasks.unblock(args.task, task_context())


def task_resume(args: argparse.Namespace) -> Result:
    return limits.resume(args.task, task_context(), args.relaunch)


def task_submit(args: argparse.Namespace) -> Result:
    return tasks.submit(args.task, task_context())


def task_review(args: argparse.Namespace) -> Result:
    if args.record:
        return tasks.record_review(args.task, Path(args.record).resolve(), args.agent, task_context())
    return tasks.review(args.task, args.type, args.agent, task_context(), args.model, args.effort,
                        args.allow_empty_diff, args.full)


def review_complete(args: argparse.Namespace) -> Result:
    if args.file == "-":
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "review.json"
            path.write_text(sys.stdin.read(), encoding="utf-8")
            return reviews.complete(args.task, args.review, path, task_context())
    return reviews.complete(args.task, args.review, Path(args.file).resolve(), task_context())


def review_wait(args: argparse.Namespace) -> Result:
    return reviews.wait(args.task, args.review, args.timeout, task_context()), []


def review_cancel(args: argparse.Namespace) -> Result:
    return reviews.cancel(args.task, args.review, args.reason, task_context()), []


def session_attach(args: argparse.Namespace) -> Result:
    return sessions.attach(args.task, args.provider, args.session, args.role, args.parent,
                           TaskStore(paths.state_dir())), []


def task_publish(args: argparse.Namespace) -> Result:
    return tasks.publish(args.task, task_context(), args.wait_ci)


def task_cleanup(args: argparse.Namespace) -> Result:
    return tasks.cleanup(args.task, task_context(), args.keep, args.ignore_hook_failure)


def task_merged(args: argparse.Namespace) -> Result:
    return tasks.mark_merged(args.task, task_context())


def task_check_deploy(args: argparse.Namespace) -> Result:
    return tasks.check_deploy(args.task, task_context())


def task_approve_category(args: argparse.Namespace) -> Result:
    return tasks.approve_category(args.task, args.category, args.note, task_context())


def task_recover(args: argparse.Namespace) -> Result:
    return tasks.recover(args.task, args.confirm, task_context(), args.replace)


def task_rework(args: argparse.Namespace) -> Result:
    return tasks.rework(args.task, args.feedback, task_context())


def init_command(args: argparse.Namespace) -> Result:
    if args.restore:
        return init.restore(paths.repo_root(), paths.state_dir(), args.restore), []
    if args.trial:
        return trial.run_trial(paths.main_checkout(), args.timeout_minutes)
    deletes = list(zip(args.delete, args.reason, strict=True))
    if args.plan:
        return init.build_plan(paths.repo_root(), paths.main_checkout(), deletes).data(), []
    return init.apply_init(paths.repo_root(), paths.main_checkout(), paths.state_dir(), args.apply, deletes,
                           args.exclude)


def board_command(args: argparse.Namespace) -> Result:
    main_checkout, state_dir = paths.main_checkout(), paths.state_dir()
    action = args.command.removeprefix("board ")
    if action == "start":
        return board.start(main_checkout, state_dir, args.port), []
    if action == "open":
        return board.open_board(main_checkout, state_dir, args.port)
    if action == "status":
        return board.status(main_checkout, state_dir), []
    if action == "stop":
        return board.stop(main_checkout, state_dir), []
    if action == "snapshot":
        return board.snapshot(task_context(), Path.home(), Path(args.file).resolve()), []
    cfg = config.load_config(main_checkout / ".factory" / "config.toml")
    board.serve(main_checkout, state_dir, args.port or cfg["board"]["port"], cfg["board"]["idle_minutes"],
                Path.home())
    return {"stopped": True}, []


def install_skill(args: argparse.Namespace) -> Result:
    return init.install_skill(Path.home()), []


def models_command(args: argparse.Namespace) -> Result:
    return models.list_models(Path.home(), args.agent), []


def doctor(args: argparse.Namespace) -> Result:
    return init.doctor(paths.repo_root(), paths.main_checkout()), []


def report_command(args: argparse.Namespace) -> Result:
    return report.build(Path.cwd()), []


def memory_check(args: argparse.Namespace) -> Result:
    root = paths.repo_root()
    return memory.check(root, config.load_config(root / ".factory" / "config.toml")["docs"]["adr"]), []


def improve_extract(args: argparse.Namespace) -> Result:
    return improve.extract(args.tasks, TaskStore(paths.state_dir()), Path.home()), []


def improve_audit(args: argparse.Namespace) -> Result:
    return improve.audit(), []


def env_lock(args: argparse.Namespace) -> Result:
    root = paths.state_dir()
    if not locks.acquire(root, args.environment, args.task, args.ttl):
        held = locks.status(root, args.environment) or {}
        message = f"{args.environment} is locked by {held.get('holder_task_id')} (heartbeat {held.get('heartbeat_at')})"
        raise FactoryError("environment_locked", message, EXIT_CONFLICT)
    return {"environment": args.environment, "acquired": True, "lock": locks.status(root, args.environment)}, []


def env_unlock(args: argparse.Namespace) -> Result:
    released = locks.release(paths.state_dir(), args.environment, args.task)
    warnings = [] if released else [f"{args.task} does not hold {args.environment}; nothing released"]
    return {"environment": args.environment, "released": released}, warnings


def env_heartbeat(args: argparse.Namespace) -> Result:
    root = paths.state_dir()
    if not locks.heartbeat(root, args.environment, args.task):
        message = f"{args.task} does not hold {args.environment}; acquire it again with env lock"
        raise FactoryError("not_lock_holder", message, EXIT_CONFLICT)
    return {"environment": args.environment, "lock": locks.status(root, args.environment)}, []


def env_status(args: argparse.Namespace) -> Result:
    return {"environment": args.environment, "lock": locks.status(paths.state_dir(), args.environment)}, []


def status(args: argparse.Namespace) -> Result:
    return tasks.status(task_context(), full=args.full)


def check_command(args: argparse.Namespace) -> Result:
    return tasks.run_checks(paths.repo_root(), task_context())


def sync_command(args: argparse.Namespace) -> Result:
    return tasks.sync_command(task_context())


def task_finish(args: argparse.Namespace) -> Result:
    return tasks.finish(args.task, args.memory, task_context())


def task_verify(args: argparse.Namespace) -> Result:
    if args.refresh:
        return tasks.refresh_manual(args.task, args.manual, args.reason.strip(), task_context())
    if args.manual:
        return tasks.verify_manual(args.task, args.manual, Path(args.evidence).resolve(), task_context(),
                                   args.by or "agent")
    only = None if args.only is None else _ids(args.only)
    return tasks.verify(args.task, task_context(), args.plan, only, args.failed)


def task_proof_plan(args: argparse.Namespace) -> Result:
    if args.template:
        return tasks.proof_plan_template(args.task, task_context()), []
    return tasks.proof_plan(args.task, Path(args.file).resolve(),
                            [Path(p).resolve() for p in args.evidence], task_context()), []


# Command name ("task launch") -> handler.
HANDLERS: dict[str, Handler] = {
    "design register": design_register,
    "design show": design_show,
    "design approve": design_approve,
    "design reject": design_reject,
    "idea list": idea_list,
    "idea add": idea_add,
    "idea drop": idea_drop,
    "idea design": idea_design,
    "design group": design_group,
    "task todo": task_todo,
    "task list": task_list,
    "task show": task_show,
    "task update": task_update,
    "task claim": task_claim,
    "task launch": task_launch,
    "task checkpoint": task_checkpoint,
    "task note": task_note,
    "task block": task_block,
    "task unblock": task_unblock,
    "task verify": task_verify,
    "task proof-plan": task_proof_plan,
    "task submit": task_submit,
    "task review": task_review,
    "task review-complete": review_complete,
    "task review-wait": review_wait,
    "task review-cancel": review_cancel,
    "task session-attach": session_attach,
    "task finish": task_finish,
    "task publish": task_publish,
    "task merged": task_merged,
    "task check-deploy": task_check_deploy,
    "task approve-category": task_approve_category,
    "task cleanup": task_cleanup,
    "task recover": task_recover,
    "task rework": task_rework,
    "task resume": task_resume,
    "status": status,
    "sync": sync_command,
    "check": check_command,
    "memory check": memory_check,
    "improve extract": improve_extract,
    "improve audit": improve_audit,
    "env lock": env_lock,
    "env unlock": env_unlock,
    "env heartbeat": env_heartbeat,
    "env status": env_status,
    "doctor": doctor,
    "report": report_command,
    "models": models_command,
    "init": init_command,
    "install-skill": install_skill,
    **{f"board {action}": board_command for action in ("start", "open", "status", "stop", "serve", "snapshot")},
}


# Commands whose human output is not the generic key/value one.
MARKDOWN: dict[str, Callable[[dict[str, Any]], str]] = {"report": report.markdown}


def build_parser() -> Parser:
    json_flag = Parser(add_help=False)
    json_flag.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="print one JSON object"
    )
    json_flag.add_argument(
        "--full", action="store_true", default=argparse.SUPPRESS,
        help="print everything, not the compact output (task review: also review the whole task diff "
             "when only the change since the last review is due)")

    description = "swfactory: build software with coding agents on Orca."
    parser = Parser(prog="swfactory", description=description, parents=[json_flag])
    parser.add_argument("--version", action="version", version=f"swfactory {__version__}")
    groups = parser.add_subparsers(dest="group", required=True, metavar="<command>")

    def command(subparsers: Any, name: str, full_name: str, help_text: str) -> Parser:
        sub: Parser = subparsers.add_parser(name, help=help_text, parents=[json_flag])
        sub.set_defaults(command=full_name)
        return sub

    command(groups, "install-skill", "install-skill", "install /factory-init for this user (once per machine)")
    command(groups, "doctor", "doctor", "analyze the repository without changing it")
    command(groups, "report", "report", "a redacted block to paste into a bug report (not doctor)")
    command(groups, "models", "models", "models Orca knows for each agent").add_argument(
        "--agent", choices=config.AGENT_NAMES)

    init_cmd = command(groups, "init", "init", "prepare the repository for the Factory")
    mode = init_cmd.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true", help="show the plan without applying it")
    mode.add_argument("--apply", metavar="PLAN_ID", help="apply exactly the confirmed plan")
    mode.add_argument("--restore", metavar="BACKUP", help="restore a backup")
    mode.add_argument("--trial", action="store_true",
                      help="try the setup and the checks in a throwaway workspace")
    init_cmd.add_argument("--timeout-minutes", type=int, metavar="N",
                          help="with --trial: the limit of each check, instead of the configured one")
    init_cmd.add_argument("--delete", action="append", default=[], metavar="PATH", help="also delete this file")
    init_cmd.add_argument("--reason", action="append", default=[], help="reason for each --delete")
    init_cmd.add_argument("--exclude", action="append", default=[], metavar="PATH", help="leave this item out")

    design = groups.add_parser("design", help="register, show, approve or reject a change")
    design_cmds = design.add_subparsers(dest="action", required=True, metavar="<action>")
    register = command(design_cmds, "register", "design register", "reserve an id, or validate a design")
    register.add_argument("change", nargs="?", type=change_id, help="omit to reserve the next id")
    register.add_argument("--slug", help="when reserving: 2-4 kebab-case words for the folder name")
    register.add_argument("--idea", help="when reserving: the board idea (I-N) this change comes from; it is retired")
    command(design_cmds, "show", "design show", "show a change").add_argument("change", type=change_id)
    approve = command(design_cmds, "approve", "design approve", "approve a change (base branch only)")
    approve.add_argument("change", type=change_id)
    approve.add_argument("--message", help="the person's literal approval message")
    reject = command(design_cmds, "reject", "design reject", "reject a change")
    reject.add_argument("change", type=change_id)
    reject.add_argument("--reason", required=True)

    group = command(design_cmds, "group", "design group", "name the group a change belongs to on the board")
    group.add_argument("change", type=change_id)
    group.add_argument("name", nargs="?", help="group name (1-60 characters)")
    group.add_argument("--clear", action="store_true", help="remove the group")

    idea = groups.add_parser("idea", help="loose ideas to design later")
    idea_cmds = idea.add_subparsers(dest="action", required=True, metavar="<action>")
    command(idea_cmds, "list", "idea list", "list ideas")
    command(idea_cmds, "add", "idea add", "save an idea").add_argument("text")
    command(idea_cmds, "drop", "idea drop", "delete an idea").add_argument("idea")
    idea_design = command(idea_cmds, "design", "idea design", "start designing an idea with an agent")
    idea_design.add_argument("idea")
    idea_design.add_argument("--agent", choices=config.AGENT_NAMES, help="default: agents.lead in the config")
    idea_design.add_argument("--model", help='model id or name as said ("opus 5.5")')
    idea_design.add_argument("--effort")

    task = groups.add_parser("task", help="task lifecycle")
    task_cmds = task.add_subparsers(dest="action", required=True, metavar="<action>")
    command(task_cmds, "list", "task list", "list tasks and their states")
    for name, help_text in (
        ("show", "show a task"),
        ("claim", "claim a task and create its Orca workspace"),
        ("unblock", "return a blocked task to its previous state"),
        ("submit", "move a task to in_review"),
        ("update", "merge the base branch into the task branch"),
        ("merged", "mark a finished task as merged (when the Factory cannot see it)"),
    ):
        command(task_cmds, name, f"task {name}", help_text).add_argument("task", type=task_id)

    publish = command(task_cmds, "publish", "task publish", "push the task branch and open a PR")
    publish.add_argument("task", type=task_id)
    publish.add_argument("--wait-ci", type=int, default=0, metavar="MINUTES",
                         help="with integrate = merge, wait up to this long for the PR's pending checks")

    todo = command(task_cmds, "todo", "task todo", "put an approved task on the to-do list")
    todo.add_argument("task", type=task_id)
    todo.add_argument("--remove", action="store_true", help="take it off the list")

    launch = command(task_cmds, "launch", "task launch", "launch the lead agent in the task workspace")
    launch.add_argument("task", type=task_id)
    launch.add_argument("--agent", choices=config.AGENT_NAMES, help="default: agents.lead in the config")
    launch.add_argument("--reviewer", choices=config.AGENT_NAMES, help="agent for the conformance review")
    launch.add_argument("--model", help='model id or name as said ("opus 5.5")')
    launch.add_argument("--effort")
    launch.add_argument("--reviewer-model", help="model of the conformance reviewer")
    launch.add_argument("--reviewer-effort")

    checkpoint = command(task_cmds, "checkpoint", "task checkpoint", "record progress, read pending notes")
    checkpoint.add_argument("task", type=task_id)
    checkpoint.add_argument("--done", required=True)
    checkpoint.add_argument("--next", required=True)

    note = command(task_cmds, "note", "task note", "leave a note for the agent")
    note.add_argument("task", type=task_id)
    note.add_argument("--text", required=True)
    note.add_argument("--pause", action="store_true", help="ask the agent to pause")

    block = command(task_cmds, "block", "task block", "move a task to blocked")
    block.add_argument("task", type=task_id)
    block.add_argument("--reason", required=True)

    verify = command(task_cmds, "verify", "task verify", "run checks and acceptance criteria")
    verify.add_argument("task", type=task_id)
    verify.add_argument("--plan", action="store_true", help="show executions and their obligations without running")
    verify.add_argument("--manual", metavar="AC", help="acceptance criterion verified by hand")
    verify.add_argument("--evidence", metavar="FILE", help="evidence file for --manual")
    verify.add_argument("--by", choices=["person", "agent"],
                        help="whose observation the --evidence is (default: agent)")
    verify.add_argument("--refresh", action="store_true",
                        help="bind the earlier --manual evidence to the current HEAD")
    verify.add_argument("--reason", help="why the evidence still holds, for --refresh")
    verify.add_argument("--only", metavar="ID[,ID...]",
                        help="run only these executions (ids from --plan, or check names)")
    verify.add_argument("--failed", action="store_true",
                        help="run only what has not passed on the current commit")

    review = command(task_cmds, "review", "task review", "launch or record a review")
    review.add_argument("task", type=task_id)
    review_mode = review.add_mutually_exclusive_group(required=True)
    review_mode.add_argument("--type", choices=["quality", "conformance"])
    review_mode.add_argument("--record", metavar="FILE", help="reviewer JSON to record")
    review.add_argument("--agent")
    review.add_argument("--model", help="default: the reviewer model chosen at launch")
    review.add_argument("--effort")
    review.add_argument("--allow-empty-diff", action="store_true",
                        help="review even if the branch changes nothing against the base")

    proof_cmd = command(task_cmds, "proof-plan", "task proof-plan", "record requirement scenarios and assertions")
    proof_cmd.add_argument("task", type=task_id)
    proof_mode = proof_cmd.add_mutually_exclusive_group(required=True)
    proof_mode.add_argument("--file", help="proof plan JSON, keyed by AC-NN and C-NN")
    proof_mode.add_argument("--template", action="store_true", help="print an empty proof plan; records nothing")
    proof_cmd.add_argument("--evidence", action="append", default=[], help="attach focused UTF-8 test evidence")

    for name, handler in (("review-complete", "deliver a reserved review result"),
                          ("review-wait", "wait for a review result without reading its terminal"),
                          ("review-cancel", "abandon a review without terminating its agent")):
        cmd = command(task_cmds, name, f"task {name}", handler)
        cmd.add_argument("task", type=task_id)
        cmd.add_argument("--review", required=True, help="review id returned at launch")
        if name == "review-complete":
            cmd.add_argument("--file", required=True, help="report JSON file, or - for stdin")
        elif name == "review-wait":
            cmd.add_argument("--timeout", type=float, default=60, help="seconds, between 0 and 60")
        else:
            cmd.add_argument("--reason", required=True)

    attach = command(task_cmds, "session-attach", "task session-attach", "associate an agent session with a task")
    attach.add_argument("task", type=task_id)
    attach.add_argument("--provider", choices=config.AGENT_NAMES, required=True)
    attach.add_argument("--session", required=True, help="provider session id")
    attach.add_argument("--role", choices=sessions.ROLES, required=True)
    attach.add_argument("--parent", help="provider parent session id, if known")

    finish = command(task_cmds, "finish", "task finish", "close a task when every gate passes")
    finish.add_argument("task", type=task_id)
    finish.add_argument("--memory", required=True, help='memory summary, or "none"')

    command(task_cmds, "check-deploy", "task check-deploy",
            "observe a merged task's deploys with each environment's deploy_check").add_argument("task", type=task_id)

    approve_category = command(task_cmds, "approve-category", "task approve-category",
                               "record the person's approval of a sensitive change category")
    approve_category.add_argument("task", type=task_id)
    approve_category.add_argument("category", help="a name under [approvals.categories] in the config")
    approve_category.add_argument("--note", required=True, help="the person's approval, in their words")

    cleanup = command(task_cmds, "cleanup", "task cleanup", "remove a merged task's workspace and local branch")
    cleanup.add_argument("task", type=task_id)
    removal = cleanup.add_mutually_exclusive_group()
    removal.add_argument("--keep", action="store_true", help="keep them, and stop offering it")
    removal.add_argument("--ignore-hook-failure", action="store_true",
                         help="remove them even if the repo's archive hook fails")

    recover = command(task_cmds, "recover", "task recover", "inspect an interrupted or blocked task")
    recover.add_argument("task", type=task_id)
    recover.add_argument("--confirm", action="store_true", help="start a new attempt")
    recover.add_argument("--replace", action="store_true",
                         help="the previous session is abandoned even if its terminal is open")

    resume = command(task_cmds, "resume", "task resume", "resume a task stopped by a usage limit")
    resume.add_argument("task", type=task_id)
    resume.add_argument("--relaunch", action="store_true",
                        help="close its agents and launch a new lead on the account active in Orca")

    rework = command(task_cmds, "rework", "task rework", "request changes on a finished task (new attempt)")
    rework.add_argument("task", type=task_id)
    rework.add_argument("--feedback", required=True, help="what the person wants changed, in their words")

    memory = groups.add_parser("memory", help="project memory maintenance")
    memory_cmds = memory.add_subparsers(dest="action", required=True, metavar="<action>")
    command(memory_cmds, "check", "memory check", "check AGENTS.md, decisions and links")

    improve_group = groups.add_parser("improve", help="evidence for improving swfactory itself")
    improve_cmds = improve_group.add_subparsers(dest="action", required=True, metavar="<action>")
    extract_cmd = command(improve_cmds, "extract", "improve extract",
                          "deterministic facts from task state and agent sessions")
    extract_cmd.add_argument("--tasks", required=True, type=task_ids, metavar="CHG-N.M,...",
                             help="comma-separated task ids")
    command(improve_cmds, "audit", "improve audit", "check swfactory's own shipped skills")

    env_group = groups.add_parser("env", help="exclusive locks on shared declared environments")
    env_cmds = env_group.add_subparsers(dest="action", required=True, metavar="<action>")
    for name, help_text in (
        ("lock", "take an environment's lock for a task (fails if another task holds it)"),
        ("unlock", "release the lock if the task holds it"),
        ("heartbeat", "keep the task's lock fresh while it works"),
        ("status", "who holds an environment's lock, if anyone"),
    ):
        env_cmd = command(env_cmds, name, f"env {name}", help_text)
        env_cmd.add_argument("environment", help="the [[environments]] name")
        if name != "status":
            env_cmd.add_argument("--task", required=True, type=task_id)
        if name == "lock":
            env_cmd.add_argument("--ttl", type=int, default=locks.DEFAULT_TTL_SECONDS, metavar="SECONDS",
                                 help="stale after this long without a heartbeat (default: %(default)s)")

    command(groups, "status", "status", "summary of changes and tasks")
    command(groups, "sync", "sync", "fetch origin and bring the base branch up to date")
    command(groups, "check", "check", "run the project checks here (for a quick change; nothing is recorded)")

    board_group = groups.add_parser("board", help="local kanban board of the tasks")
    board_cmds = board_group.add_subparsers(dest="action", required=True, metavar="<action>")
    for name, help_text in (
        ("start", "start the board in the background"),
        ("open", "start it if needed and open it in an Orca tab (or the browser)"),
        ("serve", "serve the board in the foreground"),
    ):
        command(board_cmds, name, f"board {name}", help_text).add_argument(
            "--port", type=int, help="default: board.port in .factory/config.toml")
    command(board_cmds, "status", "board status", "is the board running, and where")
    command(board_cmds, "stop", "board stop", "stop the board")
    command(board_cmds, "snapshot", "board snapshot", "write the board with its data to one HTML file").add_argument(
        "file")
    return parser


def _validate(args: argparse.Namespace) -> None:
    if args.command == "init" and len(args.delete) != len(args.reason):
        raise UsageError("swfactory init: each --delete needs its --reason")
    if args.command == "init" and args.timeout_minutes is not None:
        if not args.trial:
            raise UsageError("swfactory init: --timeout-minutes only goes with --trial")
        if args.timeout_minutes < 1:
            raise UsageError("swfactory init: --timeout-minutes must be a positive integer")
    if args.command == "task review-wait" and not 0 <= args.timeout <= 60:
        raise UsageError("review-wait --timeout must be between 0 and 60 seconds")
    if args.command == "env lock" and args.ttl <= 0:
        raise UsageError("env lock --ttl must be a positive number of seconds")
    if args.command == "design register" and args.idea and args.change:
        raise UsageError("design register --idea only goes with reserving a new change (no id)")
    if args.command == "design group" and (args.name is None) == (not args.clear):
        raise UsageError("swfactory design group: give a name or --clear")
    if args.command == "task proof-plan" and args.template and args.evidence:
        raise UsageError("proof-plan --template cannot be combined with --evidence")
    if args.command == "task review" and args.record and args.allow_empty_diff:
        raise UsageError("review --allow-empty-diff only goes with --type")
    if args.command == "task review" and args.record and args.full:
        raise UsageError("review --full only goes with --type")
    if args.command == "task verify" and args.plan and args.manual:
        raise UsageError("verify --plan cannot be combined with --manual")
    if args.command == "task verify":
        _check_partial_flags(args)
        _check_manual_flags(args)


def _ids(text: str) -> list[str]:
    return [name.strip() for name in text.split(",") if name.strip()]


def _check_partial_flags(args: argparse.Namespace) -> None:
    if args.only is None and not args.failed:
        return
    if args.only is not None and args.failed:
        raise UsageError("swfactory task verify: use --only or --failed, not both")
    if args.plan or args.manual is not None:
        raise UsageError("swfactory task verify: --only and --failed cannot be combined with --plan or --manual")
    if args.only is not None and not _ids(args.only):
        raise UsageError("swfactory task verify: --only needs at least one id")


def _check_manual_flags(args: argparse.Namespace) -> None:
    if args.refresh:
        if args.manual is None or not (args.reason or "").strip():
            raise UsageError("swfactory task verify: --refresh needs --manual and --reason")
        if args.evidence is not None or args.by is not None:
            raise UsageError("swfactory task verify: --refresh keeps the earlier evidence; "
                             "it cannot be combined with --evidence or --by")
        return
    if args.reason is not None:
        raise UsageError("swfactory task verify: --reason only goes with --refresh")
    if (args.manual is None) != (args.evidence is None):
        raise UsageError("swfactory task verify: --manual and --evidence go together")
    if args.by is not None and args.manual is None:
        raise UsageError("swfactory task verify: --by only goes with --manual")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    as_json = "--json" in argv
    try:
        args = build_parser().parse_args(argv)
        args.full = getattr(args, "full", False)
        _validate(args)
    except UsageError as exc:
        return _emit(error_envelope(FactoryError("usage_error", str(exc), EXIT_USAGE)), as_json, EXIT_USAGE)

    handler = HANDLERS[args.command]
    try:
        data, warnings = handler(args)
    except FactoryError as exc:
        return _emit(error_envelope(exc, args.full), as_json, exc.exit_code)
    except Exception as exc:  # noqa: BLE001 - last resort: still answer with the contract
        error = FactoryError("unexpected_error", f"{type(exc).__name__}: {exc}", EXIT_ERROR)
        return _emit(error_envelope(error), as_json, EXIT_ERROR)
    markdown = None if as_json else MARKDOWN.get(args.command)  # it renders the whole data
    if not args.full and markdown is None:
        data = compact(args.command, data)
    return _emit(ok_envelope(data, warnings), as_json, EXIT_OK, markdown)


def _emit(envelope: dict[str, Any], as_json: bool, code: int,
          markdown: Callable[[dict[str, Any]], str] | None = None) -> int:
    stream = sys.stdout if as_json or envelope["ok"] else sys.stderr
    text = markdown(envelope["data"]) if markdown and envelope["ok"] else render(envelope, as_json)
    print(text, file=stream)
    return code


def run() -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows pipes default to the ANSI code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
