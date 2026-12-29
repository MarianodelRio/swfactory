"""Golden tests pinning today's CLI public interface before migrating to a declarative registry.

Regenerate the checked-in golden files under `tests/fixtures/interface/` only when intentionally
changing the CLI interface:

    uv run python tests/test_interface_golden.py --write
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from test_compact import GENERIC, LONG, SHAPED

from swfactory.app import memory, report
from swfactory.app.agents import events as agent_events
from swfactory.app.agents import models, replies, run_control
from swfactory.app.design import design, planning
from swfactory.app.improve import improve
from swfactory.app.init import init, trial
from swfactory.app.pilot import pilot
from swfactory.app.quick import quick
from swfactory.app.review import reviews
from swfactory.app.task import approvals as task_approvals
from swfactory.app.task import blocks as task_blocks
from swfactory.app.task import branch as task_branch
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import claim as task_claim
from swfactory.app.task import cleanup as task_cleanup
from swfactory.app.task import execution as task_execution
from swfactory.app.task import finish as task_finish
from swfactory.app.task import launch as task_launch
from swfactory.app.task import merges as task_merges
from swfactory.app.task import publish as task_publish
from swfactory.app.task import recover as task_recover
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task import resume as task_resume
from swfactory.app.task import show as task_show
from swfactory.app.task import status as task_status
from swfactory.app.task import verify as task_verify
from swfactory.app.task_context import Context
from swfactory.board import daemon as board_daemon
from swfactory.board import page as board_page
from swfactory.board import server as board_server
from swfactory.cli import dispatch as cli
from swfactory.store import config, locks, paths, runs
from swfactory.store.state import TaskStore
from swfactory.supervisor import launcher

FIXTURES = Path(__file__).parent / "fixtures" / "interface"
TASK = "CHG-0012-01"
CHANGE = "CHG-0012"

# Extra shaped outputs beyond `test_compact.SHAPED` so custom projections, MARKDOWN, and `verify_line` are pinned.
EXTRA_SHAPED: dict[str, dict[str, Any]] = {
    "report": {"report_version": 1, "swfactory": {"version": "0.1.0"}, "git": None},
    "task verify": {
        "task": TASK, "status": "pass", "ran": ["unit"], "reused": [], "failed": [], "seconds": 1.2,
        "executions": {"check:unit": {"status": "passed"}},
        "acceptance": {"AC-01": {"status": "verified"}},
    },
    "doctor": {"problems": ["p"], "warnings": [], "factory": {"installed": True}, "checks": {}, "extra": "dropped"},
    "init": {
        "plan_id": "abc", "create": [{"path": "a"}, {"path": "b"}],
        "modify": [{"path": "c", "reason": "r", "diff": "-x"}], "text": LONG,
    },
    "quick check": {
        "passed": False,
        "checks": {"unit": {"command": "make", "status": "failed", "seconds": 1.0, "log": "/tmp/l",
                            "output": "\n".join(map(str, range(50)))}},
        "suggest_review": [{"file": "a.py"}, {"file": "b.py"}],
    },
    "task review": {
        "review_id": "r1", "prompt": LONG, "run": {"id": "r1"},
        "notes": [{"id": 1}, {"id": 2}], "findings": [{"id": "F1", "problem": LONG}], "next_step": "wait",
    },
    "task review-complete": {
        "task": TASK, "state": "in_review",
        "review": {"verdict": "fail", "findings": [{"id": "r.F1", "problem": LONG}],
                   "submitted_report": {"verdict": "fail"}, "diagnosis": {"cause": "x"},
                   "design_digest": "sha256:a", "run_id": "r"},
    },
    "improve extract": {
        "tasks": [{"id": TASK, "evidence": {"claude": {
            "sessions": 1, "tokens": {"total": 10, "models": {"x": 1}},
            "sources": [{"id": "s1", "extra": "drop"}],
        }}}],
        "repo": {"name": "r"}, "coverage_summary": {"ok": True}, "extra": LONG,
    },
    "models": {"models": [{"id": "m1"}, {"id": "m2"}], "text": LONG},
}

# Minimal valid argv suffixes for output tests (every command except `agent run` and `agent-event`).
OUTPUT_ARGV: dict[str, list[str]] = {
    "design register": [],
    "design critique start": [CHANGE],
    "design critique result": [CHANGE, "--verdict", "pass"],
    "design show": [CHANGE],
    "design approve": [CHANGE],
    "design reject": [CHANGE, "--reason", "r"],
    "idea list": [],
    "idea add": ["x"],
    "idea design": ["I-1"],
    "quick start": ["x"],
    "quick proof": ["Q-1", "--passes"],
    "quick check": ["Q-1"],
    "quick finish": ["Q-1", "--why", "w"],
    "quick drop": ["Q-1"],
    "quick list": [],
    "task list": [],
    "task checkpoint": [TASK, "--done", "d", "--next", "n"],
    "task note": [TASK, "--text", "t"],
    "task block": [TASK, "--reason", "r"],
    "task redesign": [TASK, "--reason", "r"],
    "task review": [TASK],
    "task review-complete": [TASK, "--review", "r", "--file", "f"],
    "task review-cancel": [TASK, "--review", "r", "--reason", "r"],
    "task finish": [TASK, "--memory", "none"],
    "task approve-category": [TASK, "c", "--note", "n"],
    "task rework": [TASK, "--feedback", "f"],
    "improve extract": ["--tasks", TASK],
    "improve audit": [],
    "memory check": [],
    "init": ["--plan"],
    "env lock": ["e", "--task", TASK],
    "env unlock": ["e", "--task", TASK],
    "env heartbeat": ["e", "--task", TASK],
    "env status": ["e"],
    "board start": [],
    "board open": [],
    "board status": [],
    "board stop": [],
    "board serve": [],
    "board snapshot": ["f"],
    "pilot status": [],
    "pilot mode": ["copilot"],
    "pilot pause": [],
    "pilot continue": [],
    "pilot retry": ["x"],
    "agent status": ["r"],
    "agent open": ["r"],
    "agent reply": ["r", "--stdin"],
    "status": [],
    "sync": [],
    "check": [],
    "doctor": [],
    "report": [],
    "models": [],
    "install-skill": [],
}


# --- 1. Parser structure --------------------------------------------------------------------------

def _json_value(value: Any) -> Any:
    if value is argparse.SUPPRESS:
        return "<SUPPRESS>"
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, tuple):
        return [_json_value(v) for v in value]
    if isinstance(value, list):
        return [_json_value(v) for v in value]
    if callable(value):
        return f"<callable:{value.__module__}.{value.__qualname__}>"
    return value


def _dump_action(action: argparse.Action) -> dict[str, Any]:
    choices = list(action.choices) if action.choices is not None and not isinstance(action.choices, dict) else None
    return {
        "class": type(action).__name__,
        "option_strings": list(action.option_strings),
        "dest": action.dest,
        "nargs": _json_value(action.nargs),
        "const": _json_value(action.const),
        "default": _json_value(action.default),
        "type": action.type.__name__ if action.type is not None else None,
        "choices": _json_value(choices),
        "required": action.required,
        "help": action.help,
        "metavar": _json_value(action.metavar),
    }


def _dump_parser(parser: argparse.ArgumentParser, *, help_text: str | None = None) -> dict[str, Any]:
    subparsers_action = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
    actions = [_dump_action(a) for a in parser._actions if not isinstance(a, argparse._SubParsersAction)]
    mutex = [
        {"required": group.required, "actions": [list(a.option_strings) for a in group._group_actions]}
        for group in parser._mutually_exclusive_groups
    ]
    children: list[dict[str, Any]] = []
    subparser_meta: dict[str, Any] | None = None
    if subparsers_action is not None:
        help_by_name = {ca.dest: ca.help for ca in subparsers_action._choices_actions}
        subparser_meta = {
            "dest": subparsers_action.dest,
            "required": subparsers_action.required,
            "metavar": _json_value(subparsers_action.metavar),
        }
        for name, child in subparsers_action.choices.items():
            children.append({"name": name, **_dump_parser(child, help_text=help_by_name.get(name))})
    return {
        "help": help_text,
        "description": parser.description,
        "defaults": {k: _json_value(v) for k, v in parser._defaults.items()},
        "actions": actions,
        "mutually_exclusive_groups": mutex,
        "subparsers": subparser_meta,
        "children": children,
    }


_BUILD_PARSER = cli.build_parser  # the real builder: `_reuse_parser` replaces `cli.build_parser` with the cache


@cache
def _shared_parser() -> cli.Parser:
    return _BUILD_PARSER()


@contextmanager
def _reuse_parser() -> Any:
    orig = cli.build_parser
    cli.build_parser = _shared_parser
    try:
        yield
    finally:
        cli.build_parser = orig


def collect_parser() -> dict[str, Any]:
    return _dump_parser(_shared_parser())


# --- 3. Output ------------------------------------------------------------------------------------

def collect_output() -> dict[str, Any]:
    out: dict[str, Any] = {}
    commands = sorted(set(cli.HANDLERS) - {"agent run", "agent-event", "board serve"})
    with _reuse_parser():
        for command in commands:
            data = EXTRA_SHAPED.get(command, SHAPED.get(command, GENERIC))
            base = [*command.split(), *OUTPUT_ARGV.get(command, [TASK])]
            orig_handler = cli.HANDLERS[command]
            cli.HANDLERS[command] = lambda _args, d=data: (d, [])
            try:
                modes: dict[str, Any] = {}
                for label, extra in (("human", []), ("human_full", ["--full"]),
                                     ("json", ["--json"]), ("json_full", ["--json", "--full"])):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        code = cli.main([*base, *extra])
                    modes[label] = {"exit": code, "stdout": buf.getvalue()}
                out[command] = modes
            finally:
                cli.HANDLERS[command] = orig_handler

        # Special output modes: `agent run` returns exit_code silently; `agent-event` and `board serve`
        # return 0 silently.
        for command, argv, stub_data, expected_exit in (
            ("agent run", ["agent", "run", "--run", "r1"], {"exit_code": 7}, 7),
            ("agent-event", ["agent-event", "Stop"], {}, 0),
            ("board serve", ["board", "serve", "--port", "8080"], {"stopped": True}, 0),
        ):
            orig_handler = cli.HANDLERS[command]
            cli.HANDLERS[command] = lambda _args, d=stub_data: (d, [])
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(argv)
                assert code == expected_exit
                out[command] = {"exit": code, "stdout": buf.getvalue()}
            finally:
                cli.HANDLERS[command] = orig_handler
    return out


# --- 4. Flag rules --------------------------------------------------------------------------------

FLAG_RULE_ARGVS: list[list[str]] = [
    ["init", "--plan", "--delete", "a.txt"],
    ["init", "--plan", "--timeout-minutes", "5"],
    ["init", "--trial", "--timeout-minutes", "0"],
    ["task", "wait", TASK, "--timeout", "-1"],
    ["env", "lock", "staging", "--task", TASK, "--ttl", "0"],
    ["design", "register", CHANGE, "--idea", "I-1"],
    ["idea", "add", "some text", "--from", TASK],
    ["task", "verify", TASK, "--only", "unit", "--force"],
    ["task", "verify", TASK, "--quick", "--force"],
    ["task", "verify", TASK, "--quick", "--manual", "AC-01", "--evidence", "e.txt"],
    ["task", "verify", TASK, "--only", ","],
    ["task", "verify", TASK, "--refresh"],
    ["task", "verify", TASK, "--refresh", "--manual", "AC-01", "--reason", "ok", "--evidence", "e.txt"],
    ["task", "verify", TASK, "--reason", "because"],
    ["task", "verify", TASK, "--manual", "AC-01"],
    ["task", "verify", TASK, "--by", "person"],
    ["improve", "extract", "--all", "--tasks", TASK],
    ["improve", "extract"],
    ["improve", "extract", "--until", "2026-01-02"],
    # Precedence: breaks two or more rules at once.
    ["init", "--plan", "--delete", "a.txt", "--timeout-minutes", "5"],
    ["task", "verify", TASK, "--only", "unit", "--force", "--manual", "AC-01"],
]


def collect_flag_rules() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with _reuse_parser():
        for argv in FLAG_RULE_ARGVS:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main([*argv, "--json"])
            err = json.loads(buf.getvalue())["error"]
            rows.append({"argv": argv, "exit": code, "message": err["message"], "next": err["next"]})
    return rows


# --- 5. Wiring ------------------------------------------------------------------------------------

WIRING_CALLS: list[tuple[str, list[str]]] = [
    ("install-skill", ["install-skill"]),
    ("doctor", ["doctor"]),
    ("report", ["report"]),
    ("models", ["models", "--agent", "claude"]),
    ("init (plan)", ["init", "--plan", "--delete", "a.txt", "--reason", "old", "--exclude", "x.md"]),
    ("init (apply)", ["init", "--apply", "p1", "--delete", "a.txt", "--reason", "old", "--exclude", "x.md"]),
    ("init (restore)", ["init", "--restore", "b1"]),
    ("init (trial)", ["init", "--trial", "--timeout-minutes", "5"]),
    ("design register (reserve)", ["design", "register", "--slug", "my-change", "--idea", "I-1"]),
    ("design register (existing)", ["design", "register", CHANGE]),
    ("design show", ["design", "show", CHANGE]),
    ("design approve", ["design", "approve", CHANGE, "--message", "approved", "--confirm-critique"]),
    ("design critique start", ["design", "critique", "start", CHANGE, "--agent", "claude"]),
    ("design critique result", ["design", "critique", "result", CHANGE, "--round", "C1", "--verdict", "blockers",
                                "--blocker", "b1", "--blocker", "b2", "--notes", "n"]),
    ("design reject", ["design", "reject", CHANGE, "--reason", "no"]),
    ("idea list", ["idea", "list"]),
    ("idea add", ["idea", "add", "some text", "--title", "t", "--from", TASK, "--file", "a.py:1"]),
    ("idea design", ["idea", "design", "I-1", "--agent", "claude"]),
    ("quick start", ["quick", "start", "fix bug", "--idea", "I-1"]),
    ("quick proof (passes)", ["quick", "proof", "Q-1", "--passes"]),
    ("quick proof (fails)", ["quick", "proof", "Q-1", "--fails", "pytest"]),
    ("quick check", ["quick", "check", "Q-1"]),
    ("quick finish", ["quick", "finish", "Q-1", "--why", "done", "--review", "passed", "--pr", "7"]),
    ("quick drop", ["quick", "drop", "Q-1"]),
    ("quick list", ["quick", "list", "--full"]),
    ("task list", ["task", "list", "--full"]),
    ("task show", ["task", "show", TASK]),
    ("task show (full)", ["task", "show", TASK, "--full"]),
    ("task claim", ["task", "claim", TASK]),
    ("task unblock", ["task", "unblock", TASK]),
    ("task update", ["task", "update", TASK]),
    ("task merged", ["task", "merged", TASK]),
    ("task publish", ["task", "publish", TASK, "--wait-ci", "5"]),
    ("task merge", ["task", "merge", TASK]),
    ("task todo", ["task", "todo", TASK, "--remove"]),
    ("task launch", ["task", "launch", TASK, "--agent", "claude", "--reviewer", "codex"]),
    ("task checkpoint", ["task", "checkpoint", TASK, "--done", "d", "--next", "n"]),
    ("task note", ["task", "note", TASK, "--text", "t", "--pause"]),
    ("task block", ["task", "block", TASK, "--reason", "r", "--suggest", "continue"]),
    ("task redesign", ["task", "redesign", TASK, "--reason", "r"]),
    ("task verify", ["task", "verify", TASK, "--only", "unit,lint", "--dirty"]),
    ("task verify (quick)", ["task", "verify", TASK, "--quick", "--only", "unit"]),
    ("task verify (manual)", ["task", "verify", TASK, "--manual", "AC-01", "--evidence", "e.txt", "--by", "person"]),
    ("task verify (refresh)", ["task", "verify", TASK, "--refresh", "--manual", "AC-01", "--reason", "still ok"]),
    ("task review", ["task", "review", TASK, "--agent", "codex", "--allow-empty-diff", "--whole"]),
    ("task review-complete", ["task", "review-complete", TASK, "--review", "r1", "--file", "r.json"]),
    ("task review-cancel", ["task", "review-cancel", TASK, "--review", "r1", "--reason", "r"]),
    ("task wait", ["task", "wait", TASK, "--review", "r1", "--timeout", "10"]),
    ("task wait (approval)", ["task", "wait", TASK, "--approval", "--timeout", "10"]),
    ("task finish", ["task", "finish", TASK, "--memory", "none"]),
    ("task check-deploy", ["task", "check-deploy", TASK]),
    ("task approve-category", ["task", "approve-category", TASK, "auth", "--note", "ok"]),
    ("task cleanup (keep)", ["task", "cleanup", TASK, "--keep"]),
    ("task cleanup (ignore-hook)", ["task", "cleanup", TASK, "--ignore-hook-failure"]),
    ("task setup", ["task", "setup", TASK]),
    ("task recover", ["task", "recover", TASK, "--confirm", "--replace"]),
    ("task resume", ["task", "resume", TASK, "--relaunch"]),
    ("task rework", ["task", "rework", TASK, "--feedback", "fix it"]),
    ("memory check", ["memory", "check"]),
    ("improve extract", ["improve", "extract", "--tasks", f"{TASK},CHG-0012-02",
                         "--since", "2026-01-01", "--until", "2026-01-02"]),
    ("improve audit", ["improve", "audit", "--installed"]),
    ("env lock", ["env", "lock", "staging", "--task", TASK, "--ttl", "60"]),
    ("env unlock", ["env", "unlock", "staging", "--task", TASK]),
    ("env heartbeat", ["env", "heartbeat", "staging", "--task", TASK]),
    ("env status", ["env", "status", "staging"]),
    ("status", ["status", "--full"]),
    ("sync", ["sync"]),
    ("check", ["check"]),
    ("agent run", ["agent", "run", "--run", "r1", "--repo", "subrepo"]),
    ("agent status", ["agent", "status", "r1"]),
    ("agent open", ["agent", "open", "r1"]),
    ("agent reply", ["agent", "reply", "r1", "--stdin", "--kind", "changes",
                     "--expect-event-at", "2026-01-01T00:00:00Z"]),
    ("agent-event", ["agent-event", "Stop"]),
    ("board start", ["board", "start", "--port", "8080"]),
    ("board open", ["board", "open", "--port", "8080"]),
    ("board serve", ["board", "serve", "--port", "8080"]),
    ("board status", ["board", "status"]),
    ("board stop", ["board", "stop"]),
    ("board snapshot", ["board", "snapshot", "snap.html"]),
    ("pilot status", ["pilot", "status", "--full"]),
    ("pilot mode (copilot)", ["pilot", "mode", "copilot"]),
    ("pilot mode (autopilot, max)", ["pilot", "mode", "autopilot", "--confirm", "--max", "3"]),
    ("pilot mode (autopilot)", ["pilot", "mode", "autopilot", "--confirm"]),
    ("pilot pause", ["pilot", "pause"]),
    ("pilot continue", ["pilot", "continue"]),
    ("pilot retry", ["pilot", "retry", "CHG-0001-01"]),
]


def _serialize_arg(value: Any, cwd_posix: str) -> Any:
    if isinstance(value, TaskStore):
        return {"__type__": "TaskStore", "root": _serialize_arg(value.root, cwd_posix)}
    if isinstance(value, Context):
        return {
            "__type__": "Context",
            "main_checkout": _serialize_arg(value.main_checkout, cwd_posix),
            "store_root": _serialize_arg(value.store.root, cwd_posix),
        }
    if isinstance(value, Path):
        posix = value.as_posix()
        if posix == cwd_posix:
            return "<CWD>"
        if posix.startswith(cwd_posix + "/"):
            return "<CWD>/" + posix[len(cwd_posix) + 1:]
        return posix
    if isinstance(value, list):
        return [_serialize_arg(v, cwd_posix) for v in value]
    if isinstance(value, tuple):
        return [_serialize_arg(v, cwd_posix) for v in value]
    if isinstance(value, dict):
        return {str(k): _serialize_arg(v, cwd_posix) for k, v in value.items()}
    if callable(value):
        return f"<fn:{value.__module__}.{value.__qualname__}>"
    return value


def collect_wiring() -> dict[str, list[dict[str, Any]]]:
    cwd_posix = Path.cwd().as_posix()
    recorded: list[dict[str, Any]] = []

    def make_recorder(label: str, retval: Any) -> Any:
        def _record(*args: Any, **kwargs: Any) -> Any:
            recorded.append({
                "fn": label,
                "args": [_serialize_arg(a, cwd_posix) for a in args],
                "kwargs": {k: _serialize_arg(v, cwd_posix) for k, v in kwargs.items()},
            })
            return retval
        return _record

    patch = pytest.MonkeyPatch()
    try:
        patch.setattr(paths, "require_state", lambda: None)
        patch.setattr(paths, "repo_root", lambda: Path("<REPO>"))
        patch.setattr(paths, "main_checkout", lambda: Path("<MAIN>"))
        patch.setattr(paths, "state_dir",
                      lambda repo=None: Path("<STATE>") if repo is None else Path(f"<STATE:{repo.as_posix()}>"))
        patch.setattr(paths, "changes_dir", lambda: Path("<CHANGES>"))
        patch.setattr(Path, "home", classmethod(lambda cls: Path("<HOME>")))
        patch.setattr(Path, "cwd", classmethod(lambda cls: Path("<CWD>")))
        patch.setattr(runs, "root_from_env", lambda: None)
        patch.setattr(sys, "stdin", io.StringIO("stdin-payload"))
        patch.setattr(cli, "compact", lambda _cmd, d: d)
        patch.setattr(cli, "MARKDOWN", {})

        domain_specs: list[tuple[Any, str, dict[str, Any]]] = [
            (init, "init", {"install_skill": {}, "doctor": {}, "restore": {}, "apply_init": ({}, []),
                            "build_plan": type("Plan", (), {"data": lambda self: {"plan_id": "p1"}})()}),
            (trial, "trial", {"run_trial": ({}, [])}),
            (report, "report", {"build": {"report_version": 1}}),
            (models, "models", {"list_models": ({}, [])}),
            (design, "design", {
                "reserve_change": {"change": "CHG-0099"}, "resolve_changes_dir": Path("<CHANGES>"),
                "register": ({}, []), "show": {}, "start_critique": {}, "record_critique": {},
                "approve": ({}, []), "reject": ({}, []),
            }),
            (planning, "planning", {
                "retire_idea": [], "finish_approval": [], "read": {"ideas": []},
                "add_idea": ({}, []), "design_idea": ({}, []), "set_todo": ({}, []),
            }),
            (quick, "quick", {
                "start": ({}, []), "proof_passes": ({}, []), "proof_fails": ({}, []),
                "check": ({}, []), "finish": ({}, []), "drop": ({}, []), "list_entries": ({}, []),
            }),
            (task_show, "task_show", {
                "list_tasks": {}, "show_task": {}, "brief_task": {},
            }),
            (task_status, "task_status", {
                "status": ({}, []),
            }),
            (task_claim, "task_claim", {"claim": ({}, [])}),
            (task_launch, "task_launch", {"launch": ({}, []), "setup": ({}, []), "open_run": ({}, [])}),
            (task_blocks, "task_blocks", {
                "checkpoint": ({}, []), "block": ({}, []), "unblock": ({}, []), "redesign": ({}, []),
            }),
            (task_recover, "task_recover", {"recover": ({}, []), "rework": ({}, [])}),
            (task_finish, "task_finish", {"finish": ({}, [])}),
            (task_publish, "task_publish", {"publish": ({}, [])}),
            (task_approvals, "task_approvals", {"wait_approval": {}, "approve_category": ({}, [])}),
            (task_branch, "task_branch", {"update": ({}, []), "sync_command": ({}, [])}),
            (task_catalog, "task_catalog", {"note": ({}, [])}),
            (task_cleanup, "task_cleanup", {"cleanup": ({}, [])}),
            (task_execution, "task_execution", {"run_checks": ({}, [])}),
            (task_merges, "task_merges", {"mark_merged": ({}, [])}),
            (task_remote_checks, "task_remote_checks", {"check_deploy": ({}, [])}),
            (task_verify, "task_verify", {
                "refresh_manual": ({}, []), "verify_manual": ({}, []), "verify_quick": ({}, []),
                "verify": ({}, []),
            }),
            (reviews, "reviews", {"start": ({}, []), "complete": ({}, []), "wait": {}, "cancel": {}}),
            (task_resume, "task_resume", {"resume": ({}, [])}),
            (config, "config", {"load_config": {"docs": {"adr": "docs/decisions"},
                                               "board": {"port": 4000}}}),
            (memory, "memory", {"check": {}}),
            (improve, "improve", {"window": ("2026-01-01", "2026-01-02"), "extract": {},
                                  "audit_installed": {}, "audit": {}}),
            (locks, "locks", {"acquire": True, "release": True, "heartbeat": True, "status": {}}),
            (launcher, "launcher", {"run_agent": 0}),
            (run_control, "run_control", {"status": {}}),
            (replies, "replies", {"send": {}}),
            (agent_events, "agent_events", {"agent_event": None}),
            (board_daemon, "board.daemon", {"start": {}, "open_board": ({}, []), "status": {}, "stop": {}}),
            (board_page, "board.page", {"snapshot": {}}),
            (board_server, "board.server", {"serve": None}),
            (pilot, "pilot", {"request_merge": ({"task": TASK, "state": "to_merge", "merge_requested": True}, []),
                             "status": ({}, []), "set_mode": ({}, []), "set_paused": ({}, []), "retry": ({}, [])}),
        ]
        for mod, mod_name, fns in domain_specs:
            for fn_name, retval in fns.items():
                patch.setattr(mod, fn_name, make_recorder(f"{mod_name}.{fn_name}", retval))

        result: dict[str, list[dict[str, Any]]] = {}
        with _reuse_parser():
            for label, argv in WIRING_CALLS:
                recorded.clear()
                with contextlib.redirect_stdout(io.StringIO()):
                    code = cli.main(argv)
                assert code == 0, f"{label} failed with exit {code}"
                result[label] = list(recorded)
        return result
    finally:
        patch.undo()


# --- Golden tests ---------------------------------------------------------------------------------

def _load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_parser_structure_matches_golden():
    assert collect_parser() == _load("parser.json")


def test_output_matches_golden():
    assert collect_output() == _load("output.json")


def test_flag_rules_match_golden():
    rows = collect_flag_rules()
    assert len(rows) >= len(cli.FLAG_RULES) + 1
    assert rows == _load("flag_rules.json")


def test_wiring_matches_golden():
    recorded = collect_wiring()
    # Every command in HANDLERS is exercised by at least one wiring row.
    covered = {argv[0] if argv[0] not in ("design", "idea", "quick", "task", "memory", "improve",
                                          "env", "agent", "board", "pilot")
               else ("design critique " + argv[2] if argv[:2] == ["design", "critique"] else f"{argv[0]} {argv[1]}")
               for _, argv in WIRING_CALLS}
    assert covered == set(cli.HANDLERS)
    assert recorded == _load("wiring.json")


def write_all() -> None:
    orig_gettext = argparse._  # type: ignore[attr-defined]
    argparse._ = lambda message: message  # type: ignore[attr-defined]
    try:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for filename, data in (
            ("parser.json", collect_parser()),
            ("output.json", collect_output()),
            ("flag_rules.json", collect_flag_rules()),
            ("wiring.json", collect_wiring()),
        ):
            (FIXTURES / filename).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    finally:
        argparse._ = orig_gettext  # type: ignore[attr-defined]


if __name__ == "__main__":
    if "--write" not in sys.argv:
        raise SystemExit("Pass --write to regenerate tests/fixtures/interface/*.json")
    write_all()
