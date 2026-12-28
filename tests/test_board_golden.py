"""Golden tests pinning today's board HTTP interface before migrating to a declarative registry.

Regenerate the checked-in golden files under `tests/fixtures/interface/board_*.json` only when
intentionally changing the board interface:

    uv run python tests/test_board_golden.py --write
"""

from __future__ import annotations

import http.client
import json
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from conftest import TASK
from test_board import get, home, live, post  # noqa: F401

import swfactory
from swfactory.app import (
    design,
    improve_run,
    pilot,
    planning,
    reviewers,
    run_control,
    spawn,
    task_approvals,
    task_blocks,
    task_cards,
    task_claim,
    task_cleanup,
    task_launch,
    task_publish,
    task_recover,
    task_resume,
)
from swfactory.app.task_context import Context
from swfactory.board import daemon, server
from swfactory.board import merges as board_merges
from swfactory.board import starts as board_starts
from swfactory.board import template as board_page
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import runs
from swfactory.store.state import TaskStore

FIXTURES = Path(__file__).parent / "fixtures" / "interface"
CHANGE = "CHG-0012"
GET_ROUTES = ["/health", "/", "/api/board", "/api/design", "/api/tokens", "/api/timeline"]
LONG_TEXT = "x" * 2001
LONG_FEEDBACK = "x" * 4001


# --- 1. Routes ------------------------------------------------------------------------------------

def collect_routes() -> dict[str, list[str]]:
    return {"actions": list(server.ACTIONS), "get": list(GET_ROUTES)}


# --- 2. Bad bodies --------------------------------------------------------------------------------

BAD_BODIES: list[tuple[str, str, dict[str, Any]]] = [
    ("approve: missing change", server.APPROVE_DESIGN, {}),
    ("approve: bad change id", server.APPROVE_DESIGN, {"change": TASK}),
    ("approve: bad confirm", server.APPROVE_DESIGN, {"change": CHANGE, "confirm": "yes"}),
    ("approve: change wins over confirm", server.APPROVE_DESIGN, {"change": "bad", "confirm": "yes"}),
    ("reject: missing change", server.REJECT_DESIGN, {"reason": "no"}),
    ("reject: bad change id", server.REJECT_DESIGN, {"change": TASK, "reason": "no"}),
    ("reject: missing reason", server.REJECT_DESIGN, {"change": CHANGE}),
    ("reject: change wins over reason", server.REJECT_DESIGN, {"change": "bad", "reason": ""}),
    ("request-changes: missing text", server.REQUEST_CHANGES, {"change": CHANGE}),
    ("request-changes: bad fresh", server.REQUEST_CHANGES, {"change": CHANGE, "text": "x", "fresh": "yes"}),
    ("request-changes: bad expect.event_at", server.REQUEST_CHANGES,
     {"change": CHANGE, "text": "x", "expect": {"event_at": 1}}),
    ("request-changes: missing change", server.REQUEST_CHANGES, {"text": "x"}),
    ("request-changes: text wins over fresh and change", server.REQUEST_CHANGES,
     {"text": 123, "fresh": "yes", "change": ""}),
    ("request-changes: fresh wins over change", server.REQUEST_CHANGES,
     {"text": "x", "fresh": "yes", "change": ""}),
    ("group: missing change", server.SET_GROUP, {"group": "g"}),
    ("group: bad group", server.SET_GROUP, {"change": CHANGE, "group": 123}),
    ("group: change wins over group", server.SET_GROUP, {"change": "", "group": 123}),
    ("todo: bad remove", server.TODO_TASK, {"task": TASK, "remove": "yes"}),
    ("todo: missing task", server.TODO_TASK, {}),
    ("todo: remove wins over task", server.TODO_TASK, {"task": "", "remove": "yes"}),
    ("launch: missing task", server.LAUNCH_TASK, {}),
    ("launch: bad agent", server.LAUNCH_TASK, {"task": TASK, "agent": "gpt"}),
    ("launch: bad reviewer", server.LAUNCH_TASK, {"task": TASK, "reviewer": "gpt"}),
    ("launch: task wins over agent", server.LAUNCH_TASK, {"task": "", "agent": "gpt"}),
    ("launch: agent wins over reviewer", server.LAUNCH_TASK, {"task": TASK, "agent": "gpt", "reviewer": "gpt"}),
    ("dismiss-start: missing task", server.DISMISS_START, {}),
    ("dismiss-start: long task", server.DISMISS_START, {"task": LONG_TEXT}),
    ("dismiss-merge-warnings: missing task", server.DISMISS_MERGE_WARNINGS, {}),
    ("dismiss-merge-warnings: long task", server.DISMISS_MERGE_WARNINGS, {"task": LONG_TEXT}),
    ("rework: missing task", server.REWORK_TASK, {}),
    ("rework: long feedback", server.REWORK_TASK, {"task": TASK, "feedback": LONG_FEEDBACK}),
    ("rework: bad agent", server.REWORK_TASK, {"task": TASK, "agent": "gpt"}),
    ("rework: bad reviewer", server.REWORK_TASK, {"task": TASK, "reviewer": "gpt"}),
    ("rework: task wins over feedback", server.REWORK_TASK, {"task": "", "feedback": 123}),
    ("rework: feedback wins over agent", server.REWORK_TASK, {"task": TASK, "feedback": 123, "agent": "gpt"}),
    ("resume: bad relaunch", server.RESUME_TASK, {"task": TASK, "relaunch": "yes"}),
    ("resume: missing task", server.RESUME_TASK, {}),
    ("resume: relaunch wins over task", server.RESUME_TASK, {"task": "", "relaunch": "yes"}),
    ("unblock: missing task", server.UNBLOCK_TASK, {}),
    ("unblock: bad preview", server.UNBLOCK_TASK, {"task": TASK, "preview": "yes"}),
    ("unblock: task wins over preview", server.UNBLOCK_TASK, {"task": "", "preview": "yes"}),
    ("cleanup: missing task", server.CLEANUP_TASK, {}),
    ("cleanup: bad preview", server.CLEANUP_TASK, {"task": TASK, "preview": "yes"}),
    ("cleanup: bad keep", server.CLEANUP_TASK, {"task": TASK, "keep": "yes"}),
    ("cleanup: preview wins over keep", server.CLEANUP_TASK, {"task": TASK, "preview": "yes", "keep": "yes"}),
    ("recover: missing task", server.RECOVER_TASK, {}),
    ("recover: bad agent", server.RECOVER_TASK, {"task": TASK, "agent": "gpt"}),
    ("recover: bad preview", server.RECOVER_TASK, {"task": TASK, "preview": "yes"}),
    ("recover: bad replace", server.RECOVER_TASK, {"task": TASK, "replace": "yes"}),
    ("recover: bad reviewer", server.RECOVER_TASK, {"task": TASK, "reviewer": "gpt"}),
    ("recover: agent wins over preview", server.RECOVER_TASK, {"task": TASK, "agent": "gpt", "preview": "yes"}),
    ("recover: preview wins over replace", server.RECOVER_TASK, {"task": TASK, "preview": "yes", "replace": "yes"}),
    ("approve-category: missing task", server.APPROVE_CATEGORY, {"category": "c", "note": "n"}),
    ("approve-category: missing category", server.APPROVE_CATEGORY, {"task": TASK, "note": "n"}),
    ("approve-category: missing note", server.APPROVE_CATEGORY, {"task": TASK, "category": "c"}),
    ("approve-category: task wins over category", server.APPROVE_CATEGORY,
     {"task": "", "category": "", "note": ""}),
    ("approve-category: category wins over note", server.APPROVE_CATEGORY,
     {"task": TASK, "category": "", "note": ""}),
    ("terminal: empty object (needs task)", server.FOCUS_TERMINAL, {}),
    ("terminal: blank run", server.FOCUS_TERMINAL, {"run": ""}),
    ("terminal: blank idea", server.FOCUS_TERMINAL, {"idea": ""}),
    ("terminal: run wins over idea", server.FOCUS_TERMINAL, {"run": "", "idea": ""}),
    ("stop-run: missing run", server.STOP_RUN, {}),
    ("stop-run: unknown run", server.STOP_RUN, {"run": "missing-run"}),
    ("open-run: missing run", server.OPEN_RUN, {}),
    ("check-merge: missing task", server.CHECK_MERGE, {}),
    ("merge: missing task", server.MERGE_TASK, {}),
    ("publish: missing task", server.PUBLISH_TASK, {}),
    ("add-idea: missing text", server.ADD_IDEA, {}),
    ("add-idea: bad title", server.ADD_IDEA, {"text": "idea", "title": 123}),
    ("add-idea: text wins over title", server.ADD_IDEA, {"text": "", "title": 123}),
    ("edit-idea: bad text", server.EDIT_IDEA, {"idea": "I-1", "text": 123}),
    ("edit-idea: bad title", server.EDIT_IDEA, {"idea": "I-1", "title": 123}),
    ("edit-idea: missing idea", server.EDIT_IDEA, {"text": "x"}),
    ("edit-idea: text wins over title and idea", server.EDIT_IDEA, {"text": 123, "title": 123, "idea": ""}),
    ("edit-idea: title wins over idea", server.EDIT_IDEA, {"text": "x", "title": 123, "idea": ""}),
    ("drop-idea: missing idea", server.DROP_IDEA, {}),
    ("design-idea: missing idea", server.DESIGN_IDEA, {}),
    ("design-idea: bad agent", server.DESIGN_IDEA, {"idea": "I-1", "agent": "gpt"}),
    ("design-idea: idea wins over agent", server.DESIGN_IDEA, {"idea": "", "agent": "gpt"}),
    ("improve-start: missing scope", server.IMPROVE_START, {}),
    ("improve-start: bad agent", server.IMPROVE_START, {"all": True, "agent": "gpt"}),
    ("pilot-mode: missing mode", server.PILOT_MODE, {}),
    ("pilot-mode: bad max_running", server.PILOT_MODE, {"mode": "copilot", "max_running": "2"}),
    ("pilot-mode: bad quota_threshold", server.PILOT_MODE, {"mode": "copilot", "quota_threshold": True}),
    ("pilot-pause: missing paused", server.PILOT_PAUSE, {}),
    ("pilot-pause: bad paused", server.PILOT_PAUSE, {"paused": "yes"}),
    ("pilot-retry: missing task", server.PILOT_RETRY, {}),
]


def _raw_post(
    url: str, route: str, raw_body: bytes, token: str, content_type: str = "application/json",
) -> tuple[int, Any]:
    req = urllib.request.Request(
        url + route.lstrip("/"),
        data=raw_body,
        method="POST",
        headers={"Content-Type": content_type, daemon.TOKEN_HEADER: token},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        return exc.code, json.loads(payload) if exc.headers.get_content_type() == "application/json" else payload


def collect_bad_bodies(url: str, token: str) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for label, route, body in BAD_BODIES:
        status, answer = post(url + route.lstrip("/"), body, token)
        err = answer["error"]
        rows[label] = {"route": route, "status": status, "code": err["code"], "message": err["message"]}

    for label, raw, content_type in (
        ("http: non-json content-type", b"task=x", "text/plain"),
        ("http: invalid json", b"{bad", "application/json"),
        ("http: non-object json", b'["a"]', "application/json"),
        ("http: body too large", b"{" + b" " * server.MAX_BODY + b"}", "application/json"),
    ):
        status, answer = _raw_post(url, server.LAUNCH_TASK, raw, token, content_type)
        err = answer["error"]
        rows[label] = {"route": server.LAUNCH_TASK, "status": status, "code": err["code"], "message": err["message"]}
    return rows


# --- 3. Good bodies (wiring) ----------------------------------------------------------------------

WIRING_CALLS: list[tuple[str, str, dict[str, Any]]] = [
    ("approve", server.APPROVE_DESIGN, {"change": "chg-0012", "confirm": True}),
    ("reject", server.REJECT_DESIGN, {"change": "chg-0012", "reason": "no"}),
    ("request-changes", server.REQUEST_CHANGES,
     {"change": CHANGE, "text": "  keep spaces  ", "fresh": True, "expect": {"event_at": "2026-01-01T00:00:00Z"}}),
    ("group", server.SET_GROUP, {"change": CHANGE, "group": "grp"}),
    ("todo", server.TODO_TASK, {"task": "chg-0012-01", "remove": True}),
    ("launch", server.LAUNCH_TASK, {"task": "chg-0012-01", "agent": "claude", "reviewer": "codex"}),
    ("dismiss-start", server.DISMISS_START, {"task": "chg-0012-01"}),
    ("dismiss-merge-warnings", server.DISMISS_MERGE_WARNINGS, {"task": "chg-0012-01"}),
    ("rework", server.REWORK_TASK,
     {"task": "chg-0012-01", "feedback": "fix it", "agent": "codex", "reviewer": "claude"}),
    ("resume", server.RESUME_TASK, {"task": "chg-0012-01", "relaunch": True}),
    ("unblock", server.UNBLOCK_TASK, {"task": "chg-0012-01"}),
    ("unblock (preview)", server.UNBLOCK_TASK, {"task": "chg-0012-01", "preview": True}),
    ("cleanup", server.CLEANUP_TASK, {"task": "chg-0012-01", "keep": True}),
    ("cleanup (preview)", server.CLEANUP_TASK, {"task": "chg-0012-01", "preview": True, "keep": "ignored"}),
    ("recover", server.RECOVER_TASK,
     {"task": "chg-0012-01", "agent": "claude", "reviewer": "codex", "replace": True}),
    ("recover (preview)", server.RECOVER_TASK,
     {"task": "chg-0012-01", "agent": "claude", "preview": True, "replace": "ignored", "reviewer": "gpt"}),
    ("approve-category", server.APPROVE_CATEGORY, {"task": "chg-0012-01", "category": "bookings", "note": "ok"}),
    ("terminal (run)", server.FOCUS_TERMINAL, {"run": "r1"}),
    ("terminal (idea)", server.FOCUS_TERMINAL, {"idea": "I-1"}),
    ("terminal (task)", server.FOCUS_TERMINAL, {"task": "chg-0012-01"}),
    ("stop-run", server.STOP_RUN, {"run": "r1"}),
    ("open-run", server.OPEN_RUN, {"run": "r1"}),
    ("check-merge", server.CHECK_MERGE, {"task": "chg-0012-01"}),
    ("merge", server.MERGE_TASK, {"task": "chg-0012-01"}),
    ("publish", server.PUBLISH_TASK, {"task": "chg-0012-01"}),
    ("add-idea", server.ADD_IDEA, {"text": "new idea", "title": "t"}),
    ("edit-idea", server.EDIT_IDEA, {"idea": "I-1", "title": "t", "text": "x"}),
    ("drop-idea", server.DROP_IDEA, {"idea": "I-1"}),
    ("design-idea", server.DESIGN_IDEA, {"idea": "I-1", "agent": "claude"}),
    ("improve-start", server.IMPROVE_START, {"all": True, "agent": "claude"}),
    ("pilot-mode", server.PILOT_MODE, {"mode": "pilot", "max_running": 2, "quota_threshold": 90}),
    ("pilot-pause", server.PILOT_PAUSE, {"paused": True}),
    ("pilot-retry", server.PILOT_RETRY, {"task": "CHG-0001-01"}),
]


def _serialize_arg(value: Any) -> Any:
    if isinstance(value, TaskStore):
        return {"__type__": "TaskStore", "root": _serialize_arg(value.root)}
    if isinstance(value, Context):
        return {
            "__type__": "Context",
            "main_checkout": _serialize_arg(value.main_checkout),
            "store_root": _serialize_arg(value.store.root),
        }
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, list | tuple):
        return [_serialize_arg(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _serialize_arg(v) for k, v in value.items()}
    if callable(value):
        return "<fn>"
    return value


def collect_wiring() -> dict[str, list[dict[str, Any]]]:
    recorded: list[dict[str, Any]] = []

    def make_recorder(label: str, retval: Any) -> Any:
        def _record(*args: Any, **kwargs: Any) -> Any:
            recorded.append({
                "fn": label,
                "args": [_serialize_arg(a) for a in args],
                "kwargs": {k: _serialize_arg(v) for k, v in kwargs.items()},
            })
            return retval
        return _record

    patch = pytest.MonkeyPatch()
    try:
        task_record = {"id": TASK, "attempts": [{"run": "r-lead", "agent": "claude", "terminal": "t-lead"}]}
        planning_data = {
            "designers": {CHANGE: {"run": "r-des"}},
            "ideas": [{"id": "I-1", "designing": {"run": "r-idea"}}],
        }
        run_record = {"id": "r1", "terminal": {"opener": "orca"}}

        patch.setattr(TaskStore, "read_task", make_recorder("store.read_task", task_record))
        patch.setattr(TaskStore, "update_task", make_recorder("store.update_task", task_record))

        domain_specs: list[tuple[Any, str, dict[str, Any]]] = [
            (design, "design", {"approve": ({}, []), "reject": ({}, [])}),
            (improve_run, "improve_run", {"start": ({}, [])}),
            (pilot, "pilot", {"set_mode": ({}, []), "set_paused": ({}, []), "retry": ({}, []),
                              "request_merge": ({}, [])}),
            (planning, "planning", {
                "refuse_if_revising": None, "finish_approval": [], "set_group": ({}, []), "set_todo": ({}, []),
                "add_idea": ({}, []), "edit_idea": ({}, []), "drop_idea": ({}, []),
                "design_idea": ({}, []), "read": planning_data, "request_changes": ({"run": "r-des"}, []),
            }),
            (reviewers, "reviewers", {"launch_choices": None}),
            (task_approvals, "task_approvals", {"approve_category": ({}, [])}),
            (task_cards, "task_cards", {"last_attempt": task_record["attempts"][0]}),
            (task_cleanup, "task_cleanup", {"cleanup_preview": {}, "cleanup": ({}, [])}),
            (task_claim, "task_claim", {"claim": ({}, [])}),
            (task_launch, "task_launch", {"launch": ({"run": "r-lead"}, []), "open_run": ({}, [])}),
            (task_blocks, "task_blocks", {"unblock_preview": {}, "unblock": ({}, [])}),
            (task_recover, "task_recover", {
                "rework": ({}, []), "recover_preview": {}, "recover": ({}, []),
            }),
            (task_publish, "task_publish", {"publish": ({}, [])}),
            (task_resume, "task_resume", {"resume": ({}, [])}),
            (run_control, "run_control", {"stop": True}),
            (runs, "runs", {"read": run_record, "terminal_ref": "term-1"}),
            (spawn, "spawn", {"focus": (True, "focused")}),
            (board_starts, "board_starts", {"dismiss_start": None}),
            (board_merges, "board_merges", {"check_merge": ({}, [])}),
        ]
        for mod, mod_name, fns in domain_specs:
            for fn_name, retval in fns.items():
                patch.setattr(mod, fn_name, make_recorder(f"{mod_name}.{fn_name}", retval))

        ctx = Context(Path("<MAIN>"), TaskStore(Path("<STATE>")))
        result: dict[str, list[dict[str, Any]]] = {}
        for label, route, body in WIRING_CALLS:
            recorded.clear()
            server.act(route, body, ctx)
            result[label] = list(recorded)
        return result
    finally:
        patch.undo()


# --- Golden tests ---------------------------------------------------------------------------------

def _load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_routes_match_golden():
    assert collect_routes() == _load("board_routes.json")


def test_bad_bodies_match_golden(live):  # noqa: F811
    url, token, _ = live
    actual = collect_bad_bodies(url, token)
    assert {row["route"] for row in actual.values()} == set(server.ACTIONS)
    assert actual == _load("board_bad_bodies.json")


def test_wiring_matches_golden():
    actual = collect_wiring()
    assert {route for _, route, _ in WIRING_CALLS} == set(server.ACTIONS)
    assert actual == _load("board_wiring.json")


# --- Transport, lock, start marker, GET tokens, Host/Origin ---------------------------------------

def test_request_changes_is_unlocked_while_other_actions_serialize(live, monkeypatch):  # noqa: F811
    url, token, _ = live
    entered = threading.Event()
    release = threading.Event()
    second_done = threading.Event()

    def slow_drop(*_args: Any, **_kwargs: Any) -> tuple[dict[str, Any], list[str]]:
        entered.set()
        release.wait(timeout=5)
        return {}, []

    monkeypatch.setattr(planning, "drop_idea", slow_drop)
    monkeypatch.setattr(planning, "add_idea", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(planning, "request_changes", lambda *_a, **_k: ({"change": CHANGE}, []))

    t1 = threading.Thread(target=post, args=(url + "api/ideas/drop", {"idea": "I-1"}, token), daemon=True)
    t1.start()
    assert entered.wait(timeout=5)

    def run_locked() -> None:
        post(url + "api/ideas/add", {"text": "x"}, token)
        second_done.set()

    t2 = threading.Thread(target=run_locked, daemon=True)
    t2.start()

    # Unlocked route completes immediately while `acting` is held by drop_idea.
    status, answer = post(url + "api/changes/request-changes", {"change": CHANGE, "text": "fix"}, token)
    assert (status, answer["ok"]) == (200, True)
    assert not second_done.is_set()

    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert second_done.is_set()


def test_launch_start_marker_lifecycle(live, monkeypatch):  # noqa: F811
    url, token, _ = live
    entered = threading.Event()
    release = threading.Event()
    outcome: list[FactoryError | None] = [None]

    def fake_launch(*_args: Any, **_kwargs: Any) -> tuple[dict[str, Any], list[str]]:
        entered.set()
        release.wait(timeout=5)
        if outcome[0] is not None:
            raise outcome[0]
        return {"run": "r-new"}, []

    monkeypatch.setattr(task_claim, "claim", lambda *_a, **_k: ({}, []))
    monkeypatch.setattr(task_launch, "launch", fake_launch)

    t = threading.Thread(target=post, args=(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token),
                         daemon=True)
    t.start()
    assert entered.wait(timeout=5)

    row = next(r for r in json.loads(get(url + "api/board")[1])["tasks"] if r["id"] == TASK)
    assert row["starting"] is not None and row["starting"]["since"]
    assert row["start_failed"] is None

    # A second launch while starting is refused with 409 start_running.
    status, conflict = post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)
    assert (status, conflict["error"]["code"]) == (409, "start_running")

    # Failure records start_failed until dismissed.
    outcome[0] = FactoryError("launch_failed", "boom", EXIT_PRECONDITION)
    release.set()
    t.join(timeout=5)

    row = next(r for r in json.loads(get(url + "api/board")[1])["tasks"] if r["id"] == TASK)
    assert row["starting"] is None
    assert "boom" in row["start_failed"]["reason"]

    assert post(url + "api/tasks/dismiss-start", {"task": TASK}, token)[0] == 200
    row = next(r for r in json.loads(get(url + "api/board")[1])["tasks"] if r["id"] == TASK)
    assert row["start_failed"] is None


def test_get_routes_tokens_refusal_shapes_and_host_origin(live):  # noqa: F811
    url, token, state = live
    stop_token = daemon.read_info(state)["token"]
    host_port = url.removeprefix("http://").rstrip("/")
    port = int(host_port.split(":")[1])

    def request_raw(method: str, path: str, headers: dict[str, str] | None = None) -> tuple[int, str, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, body=b"{}" if method == "POST" else None, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.getheader("Content-Type", ""), resp.read()
        finally:
            conn.close()

    # Public GETs succeed without token; /api/design refusal has {"error"} only.
    assert request_raw("GET", "/health")[0] == 200
    assert request_raw("GET", "/")[0] == 200
    status, _ctype, _body = request_raw("GET", "/api/board")
    assert status == 200
    status, _ctype, raw_design_err = request_raw("GET", "/api/design?change=CHG-9999")
    assert status == 404
    assert set(json.loads(raw_design_err)) == {"error"}

    # Token-protected GETs refuse without token or with stop_token, and return {"code", "error"} on refusal.
    for path in ("/api/tokens?task=CHG-9999-01", "/api/timeline?task=CHG-9999-01"):
        assert request_raw("GET", path)[0] == 403
        assert request_raw("GET", path, {daemon.TOKEN_HEADER: stop_token})[0] == 403
        status, _ctype, raw_err = request_raw("GET", path, {daemon.TOKEN_HEADER: token})
        assert status == 404
        assert set(json.loads(raw_err)) == {"code", "error"}

    # Host header check (GET & POST) and Origin header check (POST).
    assert request_raw("GET", "/health", {"Host": "evil.example:80"}) == (403, "text/plain", b"forbidden")
    assert request_raw("GET", "/health", {"Host": f"localhost:{port}"})[0] == 200
    assert request_raw("POST", server.ADD_IDEA, {
        "Host": "evil.example:80", "Content-Type": "application/json", daemon.TOKEN_HEADER: token,
    }) == (403, "text/plain", b"forbidden")
    assert request_raw("POST", server.ADD_IDEA, {
        "Host": host_port, "Origin": "http://evil.example",
        "Content-Type": "application/json", daemon.TOKEN_HEADER: token,
    }) == (403, "text/plain", b"forbidden")
    assert request_raw("POST", server.ADD_IDEA, {
        "Host": host_port, "Origin": f"http://localhost:{port}",
        "Content-Type": "application/json", daemon.TOKEN_HEADER: token,
    })[0] == 400  # empty {} reached action validation


# --- 7. JS routes match board.ACTIONS -------------------------------------------------------------

def test_js_routes_match_board_actions():
    root = Path(swfactory.__file__).parent / "templates" / "board"
    js = "".join((root / rel).read_text(encoding="utf-8") for rel in board_page.PARTS)
    called = set(re.findall(r'"api/([a-z/-]+)', js))
    action_routes = {r.removeprefix("/api/") for r in server.ACTIONS}
    get_routes = {"board", "design", "tokens", "timeline"}
    assert called == action_routes | get_routes


# --- Regeneration helper --------------------------------------------------------------------------

def write_all() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / ".factory" / "state"
        state.mkdir(parents=True)
        thread = threading.Thread(target=server.serve, args=(root, state, 0, root), daemon=True)
        thread.start()
        info: dict[str, Any] = {}
        deadline = time.monotonic() + 10
        while not info and time.monotonic() < deadline:
            info = daemon.read_info(state)
            time.sleep(0.02)
        assert info, "board failed to start for golden generation"
        try:
            page = get(info["url"])[1].decode()
            token = json.loads(page.split("const TOKEN = ")[1].split(";")[0])
            bad_bodies = collect_bad_bodies(info["url"], token)
        finally:
            daemon.stop(root, state)
            thread.join(timeout=10)

    for filename, data in (
        ("board_routes.json", collect_routes()),
        ("board_bad_bodies.json", bad_bodies),
        ("board_wiring.json", collect_wiring()),
    ):
        (FIXTURES / filename).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if "--write" not in sys.argv:
        raise SystemExit("Pass --write to regenerate tests/fixtures/interface/board_*.json")
    write_all()
