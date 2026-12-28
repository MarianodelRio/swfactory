"""CLI commands for repository-level checks, status, sync, memory, and self-improvement."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from swfactory.app import improve_run, task_branch, task_execution, task_status
from swfactory.app import why as app_why
from swfactory.cli.spec import TASK_ID, Command, Group, Result, arg, state_dir, task_context, task_ids
from swfactory.core.output import EXIT_USAGE, Compact, FactoryError, compact_checks
from swfactory.store import config, paths
from swfactory.store.state import TaskStore

_EXTRACT_EVIDENCE = ("sessions", "subagents", "tool_calls", "repeated_failing_commands", "command_outcomes", "tokens")
_EXTRACT_TOKEN_DROP = ("models", "subagent_cost_states", "scope")
_EXTRACT_SOURCE = ("id", "role", "attribution", "continues", "start", "end")


def _status(data: dict[str, Any]) -> dict[str, Any]:
    rows = []
    for row in data["tasks"]:
        kept = {key: row[key] for key in ("id", "state", "next_step")}
        if "verify_lock" in row:
            kept["verify_lock"] = row["verify_lock"]
        if row.get("unpublished"):
            kept["unpublished"] = True
        if row.get("merge_requested"):
            kept["merge_requested"] = True
        if scanning := row.get("code_scanning"):
            if scanning["count"]:
                kept["code_scanning"] = scanning
        if "why" in row and row["state"] != "done":
            kept["why"] = app_why.compact_why(row["why"])
        if "card" in row and row["state"] != "done":
            kept["card"] = app_why.compact_card(row["card"])
        rows.append(kept)
    changes = [{"id": c["id"], "why": app_why.compact_why(c["why"]), "card": app_why.compact_card(c["card"])}
               for c in (data.get("changes") or [])]
    return {
        "summary": data["summary"],
        "tasks": rows,
        **({"changes": changes} if "changes" in data else {}),
        **({"lingering_agents": data["lingering_agents"]} if data.get("lingering_agents") else {}),
        **({"pilot": data["pilot"]} if "pilot" in data else {}),
    }


def _status_markdown(data: dict[str, Any]) -> str:
    lines: list[str] = []
    if pilot := data.get("pilot"):
        mode = pilot.get("mode", "copilot")
        paused = " (paused)" if pilot.get("paused") else ""
        engine = pilot.get("engine") or {}
        err = engine.get("error")
        busy = mode == "autopilot" or pilot.get("merge_requests")
        stopped = " (engine stopped)" if busy and not engine.get("running") and not err else ""
        nxt = (pilot.get("next") or {}).get("text") or ""
        line = f"Pilot: {mode}{paused}{stopped} · {pilot.get('running', 0)}/{pilot.get('max_running', 2)} · next: {nxt}"
        if err:
            line += f" · error: {err}"
        lines.append(line)
    for c in data.get("changes") or []:
        why = c.get("why") or {}
        text = why.get("text") or ""
        nxt = why.get("next") or ""
        lines.append(f"{c['id']}: {text}" + (f" Next: {nxt}" if nxt and nxt != "Nothing." else ""))
    for row in data.get("tasks") or []:
        why = row.get("why") or {}
        text = why.get("text") or row.get("state") or ""
        nxt = why.get("next") or row.get("next_step") or ""
        suffix = f" Next: {nxt}" if nxt and nxt != "Nothing to do." else ""
        lines.append(f"{row['id']} [{row['state']}]: {text}{suffix}")
    for agent in data.get("lingering_agents") or []:
        lines.append(f"! {agent['task']}: its {agent['role']} agent is still open; close its terminal when you no "
                     "longer need it")
    return "\n".join(lines) if lines else "No tasks."


def _improve_extract(data: dict[str, Any]) -> dict[str, Any]:
    """`improve extract` for the skill's summary: per task its lifecycle, verifies, error codes and
    sessions with their roles; no file paths, raw counts or per-model cost states."""
    def provider(entry: dict[str, Any]) -> dict[str, Any]:
        kept = {key: entry[key] for key in _EXTRACT_EVIDENCE if key in entry}
        if isinstance(kept.get("tokens"), dict):
            kept["tokens"] = {k: v for k, v in kept["tokens"].items() if k not in _EXTRACT_TOKEN_DROP}
        return {**kept, "sources": [{k: s[k] for k in _EXTRACT_SOURCE if k in s} for s in entry.get("sources", [])]}

    tasks_out = [{**{k: v for k, v in task.items() if k != "evidence"},
                  **({"evidence": {name: provider(entry) for name, entry in task["evidence"].items()}}
                     if "evidence" in task else {})}
                 for task in data.get("tasks", [])]
    return {**data, "tasks": tasks_out} if "tasks" in data else data


def memory_check(args: argparse.Namespace) -> Result:
    from swfactory.app import memory

    root = paths.repo_root()
    return memory.check(root, config.load_config(root / ".factory" / "config.toml")["docs"]["adr"]), []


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
    from swfactory.app import improve

    main = paths.main_checkout()
    since, until = improve.window(args.since, args.until, main)
    return improve.extract(args.tasks or [], TaskStore(state_dir()), Path.home(), since, until, main,
                           all_tasks=args.all)


def improve_audit(args: argparse.Namespace) -> Result:
    from swfactory.app import improve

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
            handler=lambda a: (improve_extract(a), []),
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
        Command(
            name="improve start",
            help="start /factory-improve in the main checkout",
            args=(
                arg("--since", metavar="DATE|COMMIT",
                    help="analyze from a date or commit on (UTC unless an offset is given)"),
                arg("--all", action="store_true", help="analyze all recorded sessions"),
                arg("--agent", choices=config.AGENT_NAMES, help="provider to run the analyst"),
            ),
            handler=lambda a: improve_run.start(a.since, a.all, a.agent, task_context()),
            examples=(("--all",),),
        ),
    ),
)

STATUS = Command(
    name="status",
    help="summary of changes and tasks",
    handler=lambda a: task_status.status(task_context(), full=a.full),
    compact=Compact(_status, ("tasks", "changes")),
    markdown=_status_markdown,
    markdown_unless_full=True,
    examples=((),),
)

SYNC = Command(
    name="sync",
    help="fetch origin and bring the base branch up to date",
    handler=lambda _: task_branch.sync_command(task_context()),
    examples=((),),
)

CHECK = Command(
    name="check",
    help="run the project checks here (for a quick change; nothing is recorded)",
    handler=lambda _: task_execution.run_checks(paths.repo_root(), task_context()),
    compact=Compact(compact_checks, ("checks",)),
    examples=((),),
)
