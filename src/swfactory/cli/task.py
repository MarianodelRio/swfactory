"""CLI commands for the task lifecycle."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.app import pilot as app_pilot
from swfactory.app import (
    planning,
    reviews,
    sessions,
    task_approvals,
    task_blocks,
    task_branch,
    task_catalog,
    task_claim,
    task_cleanup,
    task_finish,
    task_launch,
    task_merges,
    task_publish,
    task_recover,
    task_remote_checks,
    task_resume,
)
from swfactory.app import task_show as _task_show
from swfactory.app import task_verify as _task_verify
from swfactory.cli.spec import TASK_ID, Command, Group, OneOf, Result, Rule, arg, state_dir, task_context, task_id
from swfactory.core.output import Compact
from swfactory.store import config, paths
from swfactory.store.state import TaskStore

TASK_ARG = arg("task", type=task_id)


def _ids(text: str) -> list[str]:
    return [name.strip() for name in text.split(",") if name.strip()]


def _task_list(data: dict[str, Any]) -> dict[str, Any]:
    return {"tasks": [{key: task[key] for key in ("id", "title", "state")} for task in data["tasks"]]}


def _wait(data: dict[str, Any]) -> dict[str, Any]:
    """`task wait` without `--full`."""
    if "sensitive" in data:  # `--approval`
        return {key: data[key] for key in ("pending", "sensitive", "next_step") if key in data}
    if data["pending"]:
        return {"pending": True, **{key: data[key] for key in ("waiting_for_person", "next_step") if key in data}}
    if "limited" in data:
        return {key: data[key] for key in ("pending", "limited", "next_step")}
    if "stalled" in data:
        return {key: data[key] for key in ("pending", "stalled", "next_step")}
    review = data["review"]
    if not review:
        return {"pending": False, "status": data["run"]["status"]}
    counts = {severity: sum(f["severity"] == severity for f in review["findings"])
              for severity in ("blocker", "major", "minor")}
    summary = {"verdict": review["verdict"], "round": review["round"], "findings": counts, "open": data["open"]}
    return {**summary, "historical": True} if review.get("historical") else summary


def wait_line(data: dict[str, Any]) -> str:
    """`task wait` for a person: one line."""
    summary = _wait(data)
    if "sensitive" in summary:
        waiting = ", ".join(f"{c['category']} ({', '.join(c['files'])})" for c in summary["sensitive"]
                            if c["state"] != "approved")
        return f"approval pending: {waiting}" if waiting else "sensitive categories approved"
    if summary.get("pending"):
        return "review pending" + (f": {summary['waiting_for_person']}" if "waiting_for_person" in summary else "")
    if "stalled" in summary:
        return f"review stalled: {summary['stalled']}; {summary['next_step']}"
    if "limited" in summary:
        stopped = summary["limited"]
        return (f"reviewer limited ({stopped['provider']}, resets {stopped['resets_at'] or 'unknown'}): "
                f"{summary['next_step']}")
    if "status" in summary:
        return f"review {summary['status']}"
    counts = ", ".join(f"{count} {severity}" for severity, count in summary["findings"].items())
    line = f"review {summary['verdict']}, round {summary['round']}: {counts}"
    if summary.get("historical"):
        line += " (historical: it does not cover the current work)"
    for finding in summary["open"]:
        where = ":".join(str(finding[key]) for key in ("file", "line") if finding[key])
        line += f"; open {finding['id']} {where}: {' '.join(finding['problem'].split())}"
    return line


def _acceptance(entries: dict[str, Any]) -> dict[str, Any]:
    """Criteria verified here, out of all; those left to the PR's CI are not pending."""
    status = {ac: entry.get("status") for ac, entry in entries.items()}
    return {"verified": sum(s == "verified" for s in status.values()), "total": len(status),
            "pending": [ac for ac, s in status.items() if s not in ("verified", "deferred")]}


def _verify(data: dict[str, Any]) -> dict[str, Any]:
    """`task verify` after a run; `--manual` and `--refresh` are left as they are."""
    if "executions" not in data:
        return data
    out: dict[str, Any] = {
        "status": data["status"], "ran": data["ran"], "reused": data["reused"],
        "failed": [{"id": f["id"], "evidence": f["evidence"]} for f in data["failed"]],
        "seconds": data["seconds"],
    }
    if data.get("quick"):
        out["quick"] = True
    if "acceptance" in data:
        out["acceptance"] = _acceptance(data["acceptance"])
    return out


def verify_line(data: Mapping[str, Any]) -> str | None:
    """The one line a person reads after `task verify`; None for `--manual` and `--refresh`."""
    if "executions" not in data:
        return None
    if data.get("quick"):
        if data["status"] == "pass":
            return (f"{data['task']} verify --quick: PASS — ran {len(data['ran'])} checks "
                    f"(no evidence recorded); {data['seconds']} s")
        failed = ", ".join(f"{f['id'].removeprefix('check:')} ({f['reason']})"
                           + (f" — log: {f['evidence']}" if f["evidence"] else "") for f in data["failed"])
        return f"{data['task']} verify --quick: FAIL {failed}"
    ac = _acceptance(data["acceptance"])
    criteria = f"AC {ac['verified']}/{ac['total']} verified"
    if deferred := ac["total"] - ac["verified"] - len(ac["pending"]):
        criteria += f", {deferred} left to CI"
    if ac["pending"]:
        criteria += f" (pending: {', '.join(ac['pending'])})"
    if data["status"] == "pass":
        return (f"{data['task']} verify: PASS — ran {len(data['ran'])}, reused {len(data['reused'])} checks; "
                f"{criteria}; {data['seconds']} s")
    failed = ", ".join(f"{f['id'].removeprefix('check:')} ({f['reason']})"
                       + (f" — evidence: {f['evidence']}" if f["evidence"] else "") for f in data["failed"])
    return f"{data['task']} verify: FAIL {failed}; {criteria}"


def _review_started(data: dict[str, Any]) -> dict[str, Any]:
    """`task review` without the reviewer's prompt and the reserved run: the lead never relays them."""
    return {k: v for k, v in data.items() if k not in ("prompt", "run")}


def _review_completed(data: dict[str, Any]) -> dict[str, Any]:
    """`task review-complete` without what the report repeats (`submitted_report`), the diagnosis and the digest."""
    drop = ("submitted_report", "diagnosis", "design_digest")
    review = {k: v for k, v in data.get("review", {}).items() if k not in drop}
    return {**data, "review": review} if "review" in data else data


def task_show(args: argparse.Namespace) -> Result:
    show = _task_show.show_task if args.full else _task_show.brief_task
    return show(args.task, task_context()), []


def task_verify(args: argparse.Namespace) -> Result:
    if args.refresh:
        return _task_verify.refresh_manual(args.task, args.manual, args.reason.strip(), task_context())
    if args.manual:
        return _task_verify.verify_manual(args.task, args.manual, Path(args.evidence).resolve(), task_context(),
                                          args.by or "agent")
    only = None if args.only is None else _ids(args.only)
    if args.quick:
        return _task_verify.verify_quick(args.task, task_context(), only)
    return _task_verify.verify(args.task, task_context(), only, args.force, args.dirty)


def review_complete(args: argparse.Namespace) -> Result:
    if args.file == "-":
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "review.json"
            path.write_text(sys.stdin.read(), encoding="utf-8")
            return reviews.complete(args.task, args.review, path, task_context())
    return reviews.complete(args.task, args.review, Path(args.file).resolve(), task_context())


def task_merge(args: argparse.Namespace) -> Result:
    from swfactory.board import daemon

    ctx = task_context()
    data, warnings = app_pilot.request_merge(ctx, args.task)
    if data["merge_requested"]:
        board = daemon.start(paths.main_checkout(), ctx.store.root, None)  # the engine serves the request
        data = {**data, "board": board,
                "message": f"{args.task} merges once CI and the review pass; see swfactory status."}
    return data, warnings


def session_attach(args: argparse.Namespace) -> Result:
    return sessions.attach(args.task, args.provider, args.session, args.role, args.parent,
                           TaskStore(state_dir())), []


TASK = Group(
    name="task",
    help="task lifecycle",
    commands=(
        Command(
            name="task list",
            help="list tasks and their states",
            handler=lambda a: (_task_show.list_tasks(task_context(), observe=a.full), []),
            compact=Compact(_task_list, ("tasks",)),
            examples=((),),
        ),
        Command(
            name="task show",
            help="show a task",
            args=(TASK_ARG,),
            handler=task_show,
            compact=Compact(payload=("rework",)),  # `task_show.brief_task` already built the compact shape
            examples=((TASK_ID,),),
        ),
        Command(
            name="task claim",
            help="claim a task and create its workspace",
            args=(TASK_ARG,),
            handler=lambda a: task_claim.claim(a.task, task_context()),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task unblock",
            help="return a blocked task to its previous state",
            args=(TASK_ARG,),
            handler=lambda a: task_blocks.unblock(a.task, task_context()),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task update",
            help="merge the base branch into the task branch",
            args=(TASK_ARG,),
            handler=lambda a: task_branch.update(a.task, task_context()),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task merged",
            help="mark a finished task as merged (when the Factory cannot see it)",
            args=(
                TASK_ARG,
                arg("--confirm", action="store_true",
                    help="confirm it is merged when neither git nor GitHub shows it"),
            ),
            handler=lambda a: task_merges.mark_merged(a.task, task_context(), confirm=bool(a.confirm)),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task publish",
            help="push the task branch and open a PR",
            args=(
                TASK_ARG,
                arg("--wait-ci", type=int, default=0, metavar="MINUTES",
                    help="wait up to this long for the PR's CI and report it"),
            ),
            handler=lambda a: task_publish.publish(a.task, task_context(), a.wait_ci),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task merge",
            help="ask to merge a finished task: the board merges it once CI and the review pass",
            args=(TASK_ARG,),
            handler=task_merge,
            markdown=lambda data: str(data.get("message") or f"{data.get('task')} is already merged."),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task todo",
            help="put an approved task on the to-do list",
            args=(
                TASK_ARG,
                arg("--remove", action="store_true", help="take it off the list"),
            ),
            handler=lambda a: planning.set_todo(a.task, a.remove, task_context()),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task launch",
            help="launch the lead agent in the task workspace",
            args=(
                TASK_ARG,
                arg("--agent", choices=config.AGENT_NAMES, help="default: the last attempt's, else agents.lead"),
                arg("--reviewer", choices=config.AGENT_NAMES, help="default: agents.reviewer, else the lead"),
            ),
            handler=lambda a: task_launch.launch(a.task, a.agent, a.reviewer, task_context()),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task checkpoint",
            help="record progress, read pending notes",
            args=(
                TASK_ARG,
                arg("--done", required=True),
                arg("--next", required=True),
            ),
            handler=lambda a: task_blocks.checkpoint(a.task, a.done, a.next, task_context()),
            compact=Compact(payload=("notes",)),
            examples=((TASK_ID, "--done", "d", "--next", "n"),),
        ),
        Command(
            name="task note",
            help="leave a note for the agent",
            args=(
                TASK_ARG,
                arg("--text", required=True),
                arg("--pause", action="store_true", help="ask the agent to pause"),
            ),
            handler=lambda a: task_catalog.note(a.task, a.text, a.pause, task_context()),
            examples=((TASK_ID, "--text", "t"),),
        ),
        Command(
            name="task block",
            help="move a task to blocked",
            args=(
                TASK_ARG,
                arg("--reason", required=True),
                arg("--suggest", choices=task_blocks.BLOCK_SUGGESTIONS,
                    help="optional suggestion for the person: continue, set_aside, or change_design"),
            ),
            handler=lambda a: task_blocks.block(a.task, a.reason, task_context(), suggest=a.suggest),
            examples=((TASK_ID, "--reason", "r"),),
        ),
        Command(
            name="task redesign",
            help="request a design change and wait for approval",
            args=(
                TASK_ARG,
                arg("--reason", required=True),
            ),
            handler=lambda a: task_blocks.redesign(a.task, a.reason, task_context()),
            examples=((TASK_ID, "--reason", "r"),),
        ),
        Command(
            name="task verify",
            help="run checks and acceptance criteria",
            args=(
                TASK_ARG,
                arg("--manual", metavar="AC", help="acceptance criterion verified by hand"),
                arg("--evidence", metavar="FILE", help="evidence file for --manual"),
                arg("--by", choices=["person", "agent"],
                    help="whose observation the --evidence is (default: agent)"),
                arg("--refresh", action="store_true",
                    help="bind the earlier --manual evidence to the current HEAD"),
                arg("--reason", help="why the evidence still holds, for --refresh"),
                arg("--only", metavar="ID[,ID...]",
                    help="run only these executions (check:NAME, ac:AC-NN, verification:NAME or a check name)"),
                arg("--force", action="store_true",
                    help="run everything again, also what is already proven for the code as it is"),
                arg("--dirty", action="store_true",
                    help="run even when behavioral files have uncommitted changes"),
                arg("--quick", action="store_true",
                    help="run each check's quick command without recording evidence (allows uncommitted changes)"),
            ),
            rules=(
                Rule(lambda a: a.only is not None and a.force,
                     "swfactory task verify: use --only or --force, not both"),
                Rule(lambda a: a.quick and a.force, "swfactory task verify: use --quick or --force, not both"),
                Rule(lambda a: (a.only is not None or a.force or a.dirty or a.quick) and a.manual is not None,
                     "swfactory task verify: --only, --force, --dirty and --quick cannot be combined with --manual"),
                Rule(lambda a: a.only is not None and not _ids(a.only),
                     "swfactory task verify: --only needs at least one id"),
                Rule(lambda a: a.refresh and (a.manual is None or not (a.reason or "").strip()),
                     "swfactory task verify: --refresh needs --manual and --reason"),
                Rule(lambda a: a.refresh and (a.evidence is not None or a.by is not None),
                     "swfactory task verify: --refresh keeps the earlier evidence; it cannot be combined with "
                     "--evidence or --by"),
                Rule(lambda a: not a.refresh and a.reason is not None,
                     "swfactory task verify: --reason only goes with --refresh"),
                Rule(lambda a: not a.refresh and (a.manual is None) != (a.evidence is None),
                     "swfactory task verify: --manual and --evidence go together"),
                Rule(lambda a: not a.refresh and a.by is not None and a.manual is None,
                     "swfactory task verify: --by only goes with --manual"),
            ),
            handler=task_verify,
            compact=Compact(_verify, ("failed",)),
            line=verify_line,
            examples=((TASK_ID,),),
        ),
        Command(
            name="task review",
            help="launch a review; the first one moves the task to in_review",
            args=(
                TASK_ARG,
                arg("--agent", "--reviewer", choices=config.AGENT_NAMES),
                arg("--allow-empty-diff", action="store_true",
                    help="review even if the branch changes nothing against the base"),
                arg("--whole", action="store_true",
                    help="review the whole task diff when only the change since the last review is due"),
            ),
            handler=lambda a: reviews.start(a.task, a.agent, task_context(), a.allow_empty_diff, a.whole),
            compact=Compact(_review_started, ("findings", "notes")),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task review-complete",
            help="deliver a reserved review result",
            args=(
                TASK_ARG,
                arg("--review", required=True, help="review id returned at launch"),
                arg("--file", required=True, help="report JSON file, or - for stdin"),
            ),
            handler=review_complete,
            compact=Compact(_review_completed, ("findings",)),
            examples=((TASK_ID, "--review", "r", "--file", "f"),),
        ),
        Command(
            name="task review-cancel",
            help="abandon a review without terminating its agent",
            args=(
                TASK_ARG,
                arg("--review", required=True, help="review id returned at launch"),
                arg("--reason", required=True),
            ),
            handler=lambda a: (reviews.cancel(a.task, a.review, a.reason, task_context()), []),
            examples=((TASK_ID, "--review", "r", "--reason", "r"),),
        ),
        Command(
            name="task wait",
            help="wait for a review result without reading its terminal",
            args=(
                TASK_ARG,
                arg("--review", help="review id; default: the newest unfinished review"),
                arg("--approval", action="store_true",
                    help="wait for the person's approval of the sensitive categories the task touches"),
                arg("--timeout", type=float, default=300, help=f"seconds, up to {reviews.WAIT_MAX_SECONDS}"),
            ),
            rules=(
                Rule(lambda a: not 0 <= a.timeout <= reviews.WAIT_MAX_SECONDS,
                     f"wait --timeout must be between 0 and {reviews.WAIT_MAX_SECONDS} seconds"),
            ),
            handler=lambda a: (task_approvals.wait_approval(a.task, a.timeout, task_context()) if a.approval
                               else reviews.wait(a.task, a.review, a.timeout, task_context()), []),
            compact=Compact(_wait, ("findings", "open", "limited", "stalled", "waiting_for_person", "next_step")),
            markdown=wait_line,
            markdown_unless_full=True,
            examples=((TASK_ID,),),
        ),
        Command(
            name="task session-attach",
            help="associate an agent session with a task",
            args=(
                TASK_ARG,
                arg("--provider", choices=config.AGENT_NAMES, required=True),
                arg("--session", required=True, help="provider session id"),
                arg("--role", choices=sessions.ROLES, required=True),
                arg("--parent", help="provider parent session id, if known"),
            ),
            handler=session_attach,
            examples=((TASK_ID, "--provider", config.AGENT_NAMES[0], "--session", "s", "--role", "lead"),),
        ),
        Command(
            name="task finish",
            help="close a task when every gate passes",
            args=(
                TASK_ARG,
                arg("--memory", required=True, help='memory summary, or "none"'),
                arg("--summary", default="",
                    help="2-5 plain lines for a technical product manager: what changes and why"),
            ),
            handler=lambda a: task_finish.finish(a.task, a.memory, task_context(), summary=a.summary),
            compact=Compact(payload=("notes", "open_findings")),
            examples=((TASK_ID, "--memory", "none"),),
        ),
        Command(
            name="task check-deploy",
            help="observe a merged task's deploys with each environment's deploy_check",
            args=(TASK_ARG,),
            handler=lambda a: task_remote_checks.check_deploy(a.task, task_context()),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task approve-category",
            help="record the person's approval of a sensitive change category",
            args=(
                TASK_ARG,
                arg("category", help="a name under [approvals.categories] in the config"),
                arg("--note", required=True, help="the person's approval, in their words"),
            ),
            handler=lambda a: task_approvals.approve_category(a.task, a.category, a.note, task_context()),
            examples=((TASK_ID, "c", "--note", "n"),),
        ),
        Command(
            name="task cleanup",
            help="remove a merged task's workspace and local branch",
            args=(
                TASK_ARG,
                OneOf((
                    arg("--keep", action="store_true", help="keep them, and stop offering it"),
                    arg("--ignore-hook-failure", action="store_true",
                        help="remove them even if the repo's archive hook fails"),
                )),
            ),
            handler=lambda a: task_cleanup.cleanup(a.task, task_context(), a.keep, a.ignore_hook_failure),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task setup",
            help="run the task's workspace setup hook again",
            args=(TASK_ARG,),
            handler=lambda a: task_launch.setup(a.task, task_context()),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task recover",
            help="inspect an interrupted or blocked task",
            args=(
                TASK_ARG,
                arg("--confirm", action="store_true", help="start a new attempt"),
                arg("--replace", action="store_true",
                    help="the previous session is abandoned even if its terminal is open"),
            ),
            handler=lambda a: task_recover.recover(a.task, a.confirm, task_context(), a.replace),
            compact=Compact(payload=("reviews", "commits", "git_status")),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task resume",
            help="resume an interrupted task or one stopped by a usage limit",
            args=(
                TASK_ARG,
                arg("--relaunch", action="store_true",
                    help="close its agents and launch a new lead on the account active in Orca"),
            ),
            handler=lambda a: task_resume.resume(a.task, task_context(), a.relaunch),
            examples=((TASK_ID,),),
        ),
        Command(
            name="task rework",
            help="request changes on a finished task (new attempt)",
            args=(
                TASK_ARG,
                OneOf(
                    (
                        arg("--feedback", help="what the person wants changed, in their words"),
                        arg("--ci", action="store_true", help="rework once for a failed GitHub Actions CI run"),
                    ),
                    required=True,
                ),
            ),
            handler=lambda a: task_recover.rework(a.task, a.feedback or "", task_context(), ci=bool(a.ci)),
            examples=((TASK_ID, "--feedback", "f"),),
        ),
    ),
)
