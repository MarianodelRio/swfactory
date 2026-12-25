"""`swfactory` command line: argparse subcommands, output and exit codes. No logic lives here."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NoReturn

from swfactory import (
    config,
    design,
    design_model,
    improve_run,
    locks,
    paths,
    planning,
    quick,
    reviews,
    sessions,
    task_catalog,
    task_execution,
    task_remote_checks,
    task_resume,
    tasks,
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
    mask_secrets,
    ok_envelope,
    render,
    verify_line,
    wait_line,
)
from swfactory.state import TaskStore
from swfactory.task_context import Context

Result = tuple[Mapping[str, Any], list[str]]
Handler = Callable[[argparse.Namespace], Result]


class UsageError(Exception):
    def __init__(self, message: str, next: str | None = None) -> None:
        super().__init__(message)
        self.next = next


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(f"{self.prog}: {message}", f"{self.prog} --help")


def change_id(value: str) -> str:
    value = design.full_id(value)
    if not design_model.CHANGE_ID.match(value):
        raise argparse.ArgumentTypeError(f"'{value}' is not a change id (CHG-N)")
    return value


def task_id(value: str) -> str:
    return design.full_id(value)


def task_ids(value: str) -> list[str]:
    return [task_id(part) for part in value.split(",") if part.strip()]


def improve_extract(args: argparse.Namespace) -> dict[str, Any]:
    if args.all and (args.tasks is not None or args.since is not None or args.until is not None):
        raise FactoryError("usage_error", "--all cannot be combined with --tasks, --since or --until", EXIT_USAGE,
                           next="swfactory improve extract --help")
    if not args.all and args.tasks is None and args.since is None:
        raise FactoryError("usage_error", "improve extract needs --tasks, --since or --all", EXIT_USAGE,
                           next="swfactory improve extract --help")
    if args.until is not None and args.since is None:
        raise FactoryError("usage_error", "--until needs --since", EXIT_USAGE,
                           next="swfactory improve extract --help")
    from swfactory import improve

    main = paths.main_checkout()
    since, until = improve.window(args.since, args.until, main)
    return improve.extract(args.tasks or [], TaskStore(state_dir()), Path.home(), since, until, main,
                           all_tasks=args.all)


def improve_audit(args: argparse.Namespace) -> Result:
    from swfactory import improve

    return (improve.audit_installed(paths.repo_root()) if args.installed else improve.audit()), []


def doctor_command(args: argparse.Namespace) -> Result:
    from swfactory import init

    return init.doctor(paths.repo_root(), paths.main_checkout()), []


def report_command(args: argparse.Namespace) -> Result:
    from swfactory import report

    return report.build(Path.cwd()), []


def models_command(args: argparse.Namespace) -> Result:
    from swfactory import models

    return models.list_models(Path.home(), args.agent)


def install_skill_command(args: argparse.Namespace) -> Result:
    from swfactory import init

    return init.install_skill(Path.home()), []


def design_register(args: argparse.Namespace) -> Result:
    if args.change is None:
        reserved = design.reserve_change(paths.changes_dir(), args.slug)
        warnings = planning.retire_idea(state_dir(), args.idea, reserved["change"]) if args.idea else []
        return reserved, warnings
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), paths.main_checkout(), "register")
    return design.register(args.change, changes)


def design_show(args: argparse.Namespace) -> Result:
    store = TaskStore(state_dir())
    main = paths.main_checkout()
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), main, "show")
    return design.show(args.change, changes, store, main / ".factory" / "changes"), []


def design_critique_start(args: argparse.Namespace) -> Result:
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), paths.main_checkout(), "critique start")
    return design.start_critique(args.change, changes, state_dir(), args.agent), []


def design_critique_result(args: argparse.Namespace) -> Result:
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), paths.main_checkout(), "critique result")
    return design.record_critique(args.change, changes, state_dir(), args.round, args.verdict,
                                  args.blocker, args.notes), []


def stdin_is_terminal() -> bool:
    return sys.stdin.isatty()


def design_approve(args: argparse.Namespace) -> Result:
    main = paths.main_checkout()
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), main, "approve", fallback_to_main=False)
    if args.message is None:
        if not stdin_is_terminal():
            message = "without --message, approve asks the person to type the id in a terminal"
            raise FactoryError("approval_not_confirmed", message, EXIT_PRECONDITION)
        for line in design.approval_warnings(args.change, changes, state_dir()):
            print(line, file=sys.stderr)
        print(f"Type {args.change} to approve its current design: ", end="", file=sys.stderr, flush=True)
        message, method = input(), "terminal"
    else:
        message, method = args.message, "chat"
    store = TaskStore(state_dir())
    planning.refuse_if_revising(store.root, args.change)  # its designer is still editing it
    return design.approve(args.change, changes, message, method, main, store, args.confirm_critique)


def design_reject(args: argparse.Namespace) -> Result:
    main = paths.main_checkout()
    changes = design.resolve_changes_dir(args.change, paths.changes_dir(), main, "reject", fallback_to_main=False)
    return design.reject(args.change, changes, args.reason, main, state_dir())


def state_dir() -> Path:
    """The shared state folder, after checking that this process can reach it (see `paths.require_state`)."""
    paths.require_state()
    return paths.state_dir()


def task_context() -> Context:
    return Context(paths.main_checkout(), TaskStore(state_dir()))


def task_show(args: argparse.Namespace) -> Result:
    show = tasks.show_task if args.full else tasks.brief_task
    return show(args.task, task_context()), []


def review_complete(args: argparse.Namespace) -> Result:
    if args.file == "-":
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "review.json"
            path.write_text(sys.stdin.read(), encoding="utf-8")
            return reviews.complete(args.task, args.review, path, task_context())
    return reviews.complete(args.task, args.review, Path(args.file).resolve(), task_context())


def session_attach(args: argparse.Namespace) -> Result:
    return sessions.attach(args.task, args.provider, args.session, args.role, args.parent,
                           TaskStore(state_dir())), []


def init_command(args: argparse.Namespace) -> Result:
    from swfactory import init, trial

    if args.restore:
        return init.restore(paths.repo_root(), paths.state_dir(), args.restore), []
    if args.trial:
        return trial.run_trial(paths.repo_root(), paths.main_checkout(), args.timeout_minutes)
    deletes = list(zip(args.delete, args.reason, strict=True))
    if args.plan:
        return init.build_plan(paths.repo_root(), paths.main_checkout(), deletes).data(), []
    return init.apply_init(paths.repo_root(), paths.main_checkout(), paths.state_dir(), args.apply, deletes,
                           args.exclude)


def agent_root() -> Path:
    """Where the runs live: the folder an agent's launcher passed on, else the repository's state."""
    from swfactory import runs

    return runs.root_from_env() or state_dir()


def agent_command(args: argparse.Namespace) -> Result:
    from swfactory import launcher

    action = args.command.removeprefix("agent ")
    if action == "run":
        root = paths.state_dir(args.repo) if args.repo else agent_root()
        return {"exit_code": launcher.run_agent(root, args.run, reviews.supervise)}, []
    if action == "status":
        return launcher.status(agent_root(), args.run_id), []
    if action == "open":
        return tasks.open_run(args.run_id, task_context())
    if action == "reply":
        from swfactory import replies

        return replies.send(agent_root(), task_context, args.run_id, sys.stdin.read(), args.kind, "cli",
                            args.expect_event_at), []
    return launcher.command(agent_root(), args.run_id, action, getattr(args, "prompt", None)), []


def agent_event_command(args: argparse.Namespace) -> Result:
    from swfactory import entry

    entry.agent_event(args.event)
    return {}, []


def board_command(args: argparse.Namespace) -> Result:
    from swfactory import board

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


def memory_check(args: argparse.Namespace) -> Result:
    from swfactory import memory

    root = paths.repo_root()
    return memory.check(root, config.load_config(root / ".factory" / "config.toml")["docs"]["adr"]), []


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
        message = f"{args.task} does not hold {args.environment}; acquire it again with env lock"
        raise FactoryError("not_lock_holder", message, EXIT_CONFLICT)
    return {"environment": args.environment, "lock": locks.status(root, args.environment)}, []


def task_verify(args: argparse.Namespace) -> Result:
    if args.refresh:
        return tasks.refresh_manual(args.task, args.manual, args.reason.strip(), task_context())
    if args.manual:
        return tasks.verify_manual(args.task, args.manual, Path(args.evidence).resolve(), task_context(),
                                   args.by or "agent")
    only = None if args.only is None else _ids(args.only)
    if args.quick:
        return tasks.verify_quick(args.task, task_context(), only)
    return tasks.verify(args.task, task_context(), only, args.force, args.dirty)


# Command name ("task launch") -> handler.
HANDLERS: dict[str, Handler] = {
    "design register": design_register,
    "design show": design_show,
    "design approve": design_approve,
    "design critique start": design_critique_start,
    "design critique result": design_critique_result,
    "design reject": design_reject,
    "idea list": lambda _: ({"ideas": planning.read(state_dir())["ideas"]}, []),
    "idea add": lambda a: planning.add_idea(state_dir(), a.text, a.title, from_task=a.from_task, file=a.file),
    "idea edit": lambda a: planning.edit_idea(state_dir(), a.idea, text=a.text, title=a.title),
    "idea drop": lambda a: planning.drop_idea(state_dir(), a.idea),
    "idea design": lambda a: planning.design_idea(a.idea, a.agent, task_context()),
    "quick start": lambda a: quick.start(a.what, paths.repo_root(), task_context(), idea_id=a.idea),
    "quick proof": lambda a: (quick.proof_passes(a.id, paths.repo_root(), task_context()) if a.passes
                              else quick.proof_fails(a.id, a.fails, paths.repo_root(), task_context())),
    "quick check": lambda a: quick.check(a.id, paths.repo_root(), task_context()),
    "quick finish": lambda a: quick.finish(a.id, a.why, a.review == "passed", a.pr,
                                           paths.repo_root(), task_context()),
    "quick drop": lambda a: quick.drop(a.id, task_context()),
    "quick list": lambda a: quick.list_entries(state_dir(), full=a.full),
    "design group": lambda a: planning.set_group(a.change, None if a.clear else a.name, task_context()),
    "task todo": lambda a: planning.set_todo(a.task, a.remove, task_context()),
    "task list": lambda a: (tasks.list_tasks(task_context(), observe=a.full), []),
    "task show": task_show,
    "task update": lambda a: tasks.update(a.task, task_context()),
    "task claim": lambda a: tasks.claim(a.task, task_context()),
    "task launch": lambda a: tasks.launch(a.task, a.agent, a.reviewer, task_context()),
    "task checkpoint": lambda a: tasks.checkpoint(a.task, a.done, a.next, task_context()),
    "task note": lambda a: task_catalog.note(a.task, a.text, a.pause, task_context()),
    "task block": lambda a: tasks.block(a.task, a.reason, task_context(), suggest=a.suggest),
    "task unblock": lambda a: tasks.unblock(a.task, task_context()),
    "task redesign": lambda a: tasks.redesign(a.task, a.reason, task_context()),
    "task verify": task_verify,
    "task review": lambda a: reviews.start(a.task, a.agent, task_context(), a.allow_empty_diff, a.whole),
    "task review-complete": review_complete,
    "task wait": lambda a: (tasks.wait_approval(a.task, a.timeout, task_context()) if a.approval
                            else reviews.wait(a.task, a.review, a.timeout, task_context()), []),
    "task review-cancel": lambda a: (reviews.cancel(a.task, a.review, a.reason, task_context()), []),
    "task session-attach": session_attach,
    "task finish": lambda a: tasks.finish(a.task, a.memory, task_context(), summary=a.summary),
    "task publish": lambda a: tasks.publish(a.task, task_context(), a.wait_ci),
    "task merged": lambda a: tasks.mark_merged(a.task, task_context()),
    "task check-deploy": lambda a: task_remote_checks.check_deploy(a.task, task_context()),
    "task approve-category": lambda a: tasks.approve_category(a.task, a.category, a.note, task_context()),
    "task cleanup": lambda a: tasks.cleanup(a.task, task_context(), a.keep, a.ignore_hook_failure),
    "task setup": lambda a: tasks.setup(a.task, task_context()),
    "task recover": lambda a: tasks.recover(a.task, a.confirm, task_context(), a.replace),
    "task rework": lambda a: tasks.rework(a.task, a.feedback, task_context()),
    "task resume": lambda a: task_resume.resume(a.task, task_context(), a.relaunch),
    "status": lambda a: tasks.status(task_context(), full=a.full),
    "sync": lambda _: tasks.sync_command(task_context()),
    "check": lambda _: task_execution.run_checks(paths.repo_root(), task_context()),
    "memory check": memory_check,
    "improve extract": lambda a: (improve_extract(a), []),
    "improve audit": improve_audit,
    "improve start": lambda a: improve_run.start(a.since, a.all, a.agent, task_context()),
    "env lock": env_lock,
    "env unlock": env_unlock,
    "env heartbeat": env_heartbeat,
    "env status": lambda a: ({"environment": a.environment,
                              "lock": locks.status(state_dir(), a.environment)}, []),
    "doctor": doctor_command,
    "report": report_command,
    "models": models_command,
    "init": init_command,
    "install-skill": install_skill_command,
    **{f"agent {action}": agent_command for action in ("run", "status", "stop", "restart", "open", "reply")},
    "agent-event": agent_event_command,
    **{f"board {action}": board_command for action in ("start", "open", "status", "stop", "serve", "snapshot")},
}


# Commands whose human output is not the generic key/value one.
class _Version(argparse.Action):
    """`--version` reading the installed version only when asked: looking it up costs about 50 ms."""

    def __call__(self, parser: argparse.ArgumentParser, *args: Any, **kwargs: Any) -> None:
        from swfactory import __version__

        print(f"swfactory {__version__}")
        parser.exit()


def report_markdown(data: dict[str, Any]) -> str:
    from swfactory import report

    return report.markdown(data)


MARKDOWN: dict[str, Callable[[dict[str, Any]], str]] = {"report": report_markdown, "task wait": wait_line}


def build_parser() -> Parser:
    json_flag = Parser(add_help=False)
    json_flag.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="print one JSON object"
    )
    json_flag.add_argument(
        "--full", action="store_true", default=argparse.SUPPRESS,
        help="print everything, not the compact output")

    description = "swfactory: a local software factory for coding agents (Claude Code, Codex, Antigravity)."
    parser = Parser(prog="swfactory", description=description, parents=[json_flag])
    parser.add_argument("--version", action=_Version, nargs=0, help="show the version and exit")
    groups = parser.add_subparsers(dest="group", required=True, metavar="<command>")

    def command(subparsers: Any, name: str, full_name: str, help_text: str) -> Parser:
        sub: Parser = subparsers.add_parser(name, help=help_text, parents=[json_flag])
        sub.set_defaults(command=full_name)
        return sub

    command(groups, "install-skill", "install-skill", "install /factory-init for this user (once per machine)")
    command(groups, "doctor", "doctor", "analyze the repository without changing it")
    command(groups, "report", "report", "a redacted block to paste into a bug report (not doctor)")
    command(groups, "models", "models", "the models in Orca's catalog, per agent").add_argument(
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
    approve.add_argument("--confirm-critique", action="store_true",
                         help="approve although the critical review is running, has blockers or saw another version")
    critique = command(design_cmds, "critique", "design critique", "record the critical review of a design")
    critique_cmds = critique.add_subparsers(dest="step", required=True, metavar="<step>")
    critique_start = command(critique_cmds, "start", "design critique start",
                             "the critical review of the design begins")
    critique_start.add_argument("change", type=change_id)
    critique_start.add_argument("--agent", help="who reviews (claude, codex, antigravity)")
    critique_result = command(critique_cmds, "result", "design critique result", "what the critical review found")
    critique_result.add_argument("change", type=change_id)
    critique_result.add_argument("--round", help="default: the latest round (C1, C2...)")
    critique_result.add_argument("--verdict", required=True, choices=("pass", "blockers"))
    critique_result.add_argument("--blocker", action="append", default=[], help="an open blocker; repeat it")
    critique_result.add_argument("--notes")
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
    idea_add = command(idea_cmds, "add", "idea add", "save an idea")
    idea_add.add_argument("text")
    idea_add.add_argument("--title", help="optional short one-line title")
    idea_add.add_argument("--from", dest="from_task", type=task_id, help="task (CHG-N.M) where this idea came up")
    idea_add.add_argument("--file", help="optional file or file:line where it was found")
    idea_edit = command(idea_cmds, "edit", "idea edit", "edit an idea's title or text")
    idea_edit.add_argument("idea")
    idea_edit.add_argument("--title", help="new short one-line title (empty to clear)")
    idea_edit.add_argument("--text", help="new description text")
    command(idea_cmds, "drop", "idea drop", "delete an idea").add_argument("idea")
    idea_design = command(idea_cmds, "design", "idea design", "start designing an idea with an agent")
    idea_design.add_argument("idea")
    idea_design.add_argument("--agent", choices=config.AGENT_NAMES, help="default: agents.lead in the config")

    quick_group = groups.add_parser("quick", help="short record for quick changes")
    quick_cmds = quick_group.add_subparsers(dest="action", required=True, metavar="<action>")
    q_start = command(quick_cmds, "start", "quick start", "start a quick change record")
    q_start.add_argument("what")
    q_start.add_argument("--idea", help="the board idea (I-N) this change comes from; it is retired")
    q_proof = command(quick_cmds, "proof", "quick proof", "record a failing-then-passing proof for a bug fix")
    q_proof.add_argument("id")
    q_proof_mode = q_proof.add_mutually_exclusive_group(required=True)
    q_proof_mode.add_argument("--fails", metavar="COMMAND", help="command that must fail now")
    q_proof_mode.add_argument("--passes", action="store_true", help="re-run the recorded command; it must pass")
    command(quick_cmds, "check", "quick check", "run project checks and suggest review if risky").add_argument("id")
    q_finish = command(quick_cmds, "finish", "quick finish", "finish a quick change")
    q_finish.add_argument("id")
    q_finish.add_argument("--why", required=True, help="one sentence explaining why")
    q_finish.add_argument("--review", choices=["passed"], help="mark review as passed")
    q_finish.add_argument("--pr", type=int, help="pull request number")
    command(quick_cmds, "drop", "quick drop", "drop a quick change").add_argument("id")
    command(quick_cmds, "list", "quick list", "list quick changes, newest first")

    task = groups.add_parser("task", help="task lifecycle")
    task_cmds = task.add_subparsers(dest="action", required=True, metavar="<action>")
    command(task_cmds, "list", "task list", "list tasks and their states")
    for name, help_text in (
        ("show", "show a task"),
        ("claim", "claim a task and create its workspace"),
        ("unblock", "return a blocked task to its previous state"),
        ("update", "merge the base branch into the task branch"),
        ("merged", "mark a finished task as merged (when the Factory cannot see it)"),
    ):
        command(task_cmds, name, f"task {name}", help_text).add_argument("task", type=task_id)

    publish = command(task_cmds, "publish", "task publish", "push the task branch and open a PR")
    publish.add_argument("task", type=task_id)
    publish.add_argument("--wait-ci", type=int, default=0, metavar="MINUTES",
                         help="wait up to this long for the PR's CI (merge mode: then merge; pr mode: just report it)")

    todo = command(task_cmds, "todo", "task todo", "put an approved task on the to-do list")
    todo.add_argument("task", type=task_id)
    todo.add_argument("--remove", action="store_true", help="take it off the list")

    launch = command(task_cmds, "launch", "task launch", "launch the lead agent in the task workspace")
    launch.add_argument("task", type=task_id)
    launch.add_argument("--agent", choices=config.AGENT_NAMES, help="default: the last attempt's, else agents.lead")
    launch.add_argument("--reviewer", choices=config.AGENT_NAMES, help="default: agents.reviewer, else the lead")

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
    block.add_argument("--suggest", choices=tasks.BLOCK_SUGGESTIONS,
                       help="optional suggestion for the person: continue, set_aside, or change_design")

    redesign = command(task_cmds, "redesign", "task redesign", "request a design change and wait for approval")
    redesign.add_argument("task", type=task_id)
    redesign.add_argument("--reason", required=True)

    verify = command(task_cmds, "verify", "task verify", "run checks and acceptance criteria")
    verify.add_argument("task", type=task_id)
    verify.add_argument("--manual", metavar="AC", help="acceptance criterion verified by hand")
    verify.add_argument("--evidence", metavar="FILE", help="evidence file for --manual")
    verify.add_argument("--by", choices=["person", "agent"],
                        help="whose observation the --evidence is (default: agent)")
    verify.add_argument("--refresh", action="store_true",
                        help="bind the earlier --manual evidence to the current HEAD")
    verify.add_argument("--reason", help="why the evidence still holds, for --refresh")
    verify.add_argument("--only", metavar="ID[,ID...]",
                        help="run only these executions (check:NAME, ac:AC-NN, verification:NAME or a check name)")
    verify.add_argument("--force", action="store_true",
                        help="run everything again, also what is already proven for the code as it is")
    verify.add_argument("--dirty", action="store_true",
                        help="run even when behavioral files have uncommitted changes")
    verify.add_argument("--quick", action="store_true",
                        help="run each check's quick command without recording evidence (allows uncommitted changes)")

    review = command(task_cmds, "review", "task review", "launch a review; the first one moves the task to in_review")
    review.add_argument("task", type=task_id)
    review.add_argument("--agent", "--reviewer", choices=config.AGENT_NAMES)
    review.add_argument("--allow-empty-diff", action="store_true",
                        help="review even if the branch changes nothing against the base")
    review.add_argument("--whole", action="store_true",
                        help="review the whole task diff when only the change since the last review is due")

    for name, handler in (("review-complete", "deliver a reserved review result"),
                          ("review-cancel", "abandon a review without terminating its agent")):
        cmd = command(task_cmds, name, f"task {name}", handler)
        cmd.add_argument("task", type=task_id)
        cmd.add_argument("--review", required=True, help="review id returned at launch")
        if name == "review-complete":
            cmd.add_argument("--file", required=True, help="report JSON file, or - for stdin")
        else:
            cmd.add_argument("--reason", required=True)

    wait = command(task_cmds, "wait", "task wait", "wait for a review result without reading its terminal")
    wait.add_argument("task", type=task_id)
    wait.add_argument("--review", help="review id; default: the newest unfinished review")
    wait.add_argument("--approval", action="store_true",
                      help="wait for the person's approval of the sensitive categories the task touches")
    wait.add_argument("--timeout", type=float, default=300, help=f"seconds, up to {reviews.WAIT_MAX_SECONDS}")

    attach = command(task_cmds, "session-attach", "task session-attach", "associate an agent session with a task")
    attach.add_argument("task", type=task_id)
    attach.add_argument("--provider", choices=config.AGENT_NAMES, required=True)
    attach.add_argument("--session", required=True, help="provider session id")
    attach.add_argument("--role", choices=sessions.ROLES, required=True)
    attach.add_argument("--parent", help="provider parent session id, if known")

    finish = command(task_cmds, "finish", "task finish", "close a task when every gate passes")
    finish.add_argument("task", type=task_id)
    finish.add_argument("--memory", required=True, help='memory summary, or "none"')
    finish.add_argument("--summary", default="",
                        help="2-5 plain lines for a technical product manager: what changes and why")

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

    setup = command(task_cmds, "setup", "task setup", "run the task's workspace setup hook again")
    setup.add_argument("task", type=task_id)

    recover = command(task_cmds, "recover", "task recover", "inspect an interrupted or blocked task")
    recover.add_argument("task", type=task_id)
    recover.add_argument("--confirm", action="store_true", help="start a new attempt")
    recover.add_argument("--replace", action="store_true",
                         help="the previous session is abandoned even if its terminal is open")

    resume = command(task_cmds, "resume", "task resume",
                     "resume an interrupted task or one stopped by a usage limit")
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
    extract_cmd.add_argument("--tasks", type=task_ids, metavar="CHG-N.M,...", help="comma-separated task ids")
    extract_cmd.add_argument("--since", metavar="DATE|COMMIT",
                             help="every task and main-checkout session from a date or a commit's date on "
                                  "(UTC unless an offset is given)")
    extract_cmd.add_argument("--until", metavar="DATE|COMMIT",
                             help="with --since, up to this date or commit (UTC unless an offset is given)")
    extract_cmd.add_argument("--all", action="store_true",
                             help="every recorded task and its full event span for the main checkout")
    audit_cmd = command(improve_cmds, "audit", "improve audit", "check swfactory's own shipped skills")
    audit_cmd.add_argument("--installed", action="store_true",
                           help="check the skills installed in this repository (drifted, customized, "
                                "missing, unknown) and list their rule lines")
    start_cmd = command(improve_cmds, "start", "improve start", "start /factory-improve in the main checkout")
    start_cmd.add_argument("--since", metavar="DATE|COMMIT",
                           help="analyze from a date or commit on (UTC unless an offset is given)")
    start_cmd.add_argument("--all", action="store_true", help="analyze all recorded sessions")
    start_cmd.add_argument("--agent", choices=config.AGENT_NAMES, help="provider to run the analyst")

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

    agent_group = groups.add_parser("agent", help="(internal) run and control the agents swfactory supervises")
    agent_cmds = agent_group.add_subparsers(dest="action", required=True, metavar="<action>")
    run = command(agent_cmds, "run", "agent run", "(internal) supervise the agent of a run in this terminal")
    run.add_argument("--run", required=True, help="run id")
    run.add_argument("--repo", type=Path, help="a folder of its repository (default: the current one)")
    for name, help_text in (("status", "a run's record and whether it is alive"),
                            ("stop", "stop the agent of a run"),
                            ("open", "open a terminal again for a run nobody has started"),
                            ("restart", "resume the agent of a run in its terminal"),
                            ("reply", "give the person's text (read from stdin) to a lead or designer that asks "
                                      "or is idle")):
        agent_cmd = command(agent_cmds, name, f"agent {name}", f"(internal) {help_text}")
        agent_cmd.add_argument("run_id", metavar="run", help="run id")
        if name == "restart":
            agent_cmd.add_argument("--prompt", help="what to tell the agent when it resumes")
        if name == "reply":
            agent_cmd.add_argument("--stdin", action="store_true", required=True,
                                   help="read the text from stdin (never from an argument, so it stays out of ps)")
            agent_cmd.add_argument("--kind", choices=("answer", "changes"), default="answer")
            agent_cmd.add_argument("--expect-event-at", metavar="TIME",
                                   help="the run's last_event_at you saw; refuse if the agent moved on since")
    command(groups, "agent-event", "agent-event", "(internal) record an agent hook event; reads JSON on stdin"
            ).add_argument("event", help="the hook's event name, e.g. Stop")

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


def _ids(text: str) -> list[str]:
    return [name.strip() for name in text.split(",") if name.strip()]


# (command, wrong when, usage error), checked in this order.
FLAG_RULES: tuple[tuple[str, Callable[[argparse.Namespace], object], str], ...] = (
    ("init", lambda a: len(a.delete) != len(a.reason), "swfactory init: each --delete needs its --reason"),
    ("init", lambda a: a.timeout_minutes is not None and not a.trial,
     "swfactory init: --timeout-minutes only goes with --trial"),
    ("init", lambda a: a.timeout_minutes is not None and a.timeout_minutes < 1,
     "swfactory init: --timeout-minutes must be a positive integer"),
    ("task wait", lambda a: not 0 <= a.timeout <= reviews.WAIT_MAX_SECONDS,
     f"wait --timeout must be between 0 and {reviews.WAIT_MAX_SECONDS} seconds"),
    ("env lock", lambda a: a.ttl <= 0, "env lock --ttl must be a positive number of seconds"),
    ("design register", lambda a: a.idea and a.change,
     "design register --idea only goes with reserving a new change (no id)"),
    ("design group", lambda a: (a.name is None) == (not a.clear), "swfactory design group: give a name or --clear"),
    ("task verify", lambda a: a.only is not None and a.force, "swfactory task verify: use --only or --force, not both"),
    ("task verify", lambda a: a.quick and a.force, "swfactory task verify: use --quick or --force, not both"),
    ("task verify", lambda a: (a.only is not None or a.force or a.dirty or a.quick) and a.manual is not None,
     "swfactory task verify: --only, --force, --dirty and --quick cannot be combined with --manual"),
    ("task verify", lambda a: a.only is not None and not _ids(a.only),
     "swfactory task verify: --only needs at least one id"),
    ("task verify", lambda a: a.refresh and (a.manual is None or not (a.reason or "").strip()),
     "swfactory task verify: --refresh needs --manual and --reason"),
    ("task verify", lambda a: a.refresh and (a.evidence is not None or a.by is not None),
     "swfactory task verify: --refresh keeps the earlier evidence; it cannot be combined with --evidence or --by"),
    ("task verify", lambda a: not a.refresh and a.reason is not None,
     "swfactory task verify: --reason only goes with --refresh"),
    ("task verify", lambda a: not a.refresh and (a.manual is None) != (a.evidence is None),
     "swfactory task verify: --manual and --evidence go together"),
    ("task verify", lambda a: not a.refresh and a.by is not None and a.manual is None,
     "swfactory task verify: --by only goes with --manual"),
)


def _validate(args: argparse.Namespace) -> None:
    for command, wrong, message in FLAG_RULES:
        if args.command == command and wrong(args):
            raise UsageError(message, f"swfactory {command} --help")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    as_json = "--json" in argv
    try:
        args = build_parser().parse_args(argv)
        args.full = getattr(args, "full", False)
        _validate(args)
    except UsageError as exc:
        error = FactoryError("usage_error", str(exc), EXIT_USAGE, next=exc.next)
        return _emit(error_envelope(error), as_json, EXIT_USAGE)

    handler = HANDLERS[args.command]
    try:
        data, warnings = handler(args)
    except FactoryError as exc:
        return _emit(error_envelope(exc, args.full), as_json, exc.exit_code)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - last resort: still answer with the contract
        error = FactoryError("unexpected_error", f"{type(exc).__name__}: {exc}", EXIT_ERROR)
        return _emit(error_envelope(error), as_json, EXIT_ERROR)
    if args.command == "agent run":  # the agent's own exit code; the banner was the output
        return int(data["exit_code"])
    if args.command == "agent-event":  # silent: whatever a hook prints reaches the agent
        return EXIT_OK
    # A renderer gets the whole data; `task wait --full` prints it as any other command.
    markdown = None if as_json or (args.full and args.command == "task wait") else MARKDOWN.get(args.command)
    handled = data
    if not args.full and markdown is None:
        data = compact(args.command, data)
    envelope = ok_envelope(data, warnings)
    if args.command == "task verify" and not as_json and not args.full and (line := verify_line(handled)):
        markdown = lambda _: "\n".join([line, *(f"warning: {w}" for w in warnings)])  # noqa: E731
    return _emit(envelope, as_json, EXIT_OK, markdown)


def _emit(envelope: dict[str, Any], as_json: bool, code: int,
          markdown: Callable[[dict[str, Any]], str] | None = None) -> int:
    stream = sys.stdout if as_json or envelope["ok"] else sys.stderr
    text = markdown(envelope["data"]) if markdown and envelope["ok"] else render(envelope, as_json)
    try:
        print(mask_secrets(text), file=stream)  # every error message too: git's stderr may carry a remote URL
    except BrokenPipeError:  # `swfactory ... | head`: the reader left, nothing to report
        pass
    return code


def run() -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows pipes default to the ANSI code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
