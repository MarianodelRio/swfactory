"""Shared staged board data and Playwright route handler for dev media scripts."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from typing import Any

ORIGIN = "http://127.0.0.1:8765"
PR_URL = "https://github.com/example/bookings-api/pull/12"

DESIGN = """# Waitlist for full rooms

## Context
A full room refuses the booking today, and the person has to come back and try again.

## Goal and scope
When a room is full, people join a waitlist.
When a place frees up, the first one in line is offered it.
They have 24 hours to accept before it goes to the next one.

## Acceptance criteria
- AC-01: Given a full room, when a person books it, then they join the waitlist — verified by: test
- AC-02: Given a waitlist, when a booking is cancelled, then the first person is offered the place — verified by: test
- AC-03: Given an offer, when it is sent, then the person gets an email — verified by: test

## Approach
A `waitlist` table, one service that offers freed places in order, and the existing mailer.

## Tasks
```yaml
- id: CHG-1.1
  title: Add the waitlist model and API
  depends_on: []
- id: CHG-1.2
  title: Offer a freed place to the next person
  depends_on: [CHG-1.1]
- id: CHG-1.3
  title: Email the person who is offered a place
  depends_on: [CHG-1.2]
```
"""

TITLES = {
    "CHG-1.1": "Add the waitlist model and API",
    "CHG-1.2": "Offer a freed place to the next person",
    "CHG-1.3": "Email the person who is offered a place",
}
BRIEFS = {
    "CHG-1.1": "A waitlist table and the endpoint to join it.",
    "CHG-1.2": "When a booking is cancelled, offer the place to the first in line.",
    "CHG-1.3": "Send the offer by email with the existing mailer.",
}
CRITERIA = [
    ("AC-01", "Given a full room, when a person books it, then they join the waitlist"),
    ("AC-02", "Given a waitlist, when a booking is cancelled, then the first person is offered the place"),
    ("AC-03", "Given an offer, when it is sent, then the person gets an email"),
]
SUMMARY = {
    "goal": (
        "When a room is full, people join a waitlist.\n"
        "When a place frees up, the first one in line is offered it.\n"
        "They have 24 hours to accept before it goes to the next one."
    ),
    "tasks": [
        {
            "id": tid,
            "title": TITLES[tid],
            "brief": BRIEFS[tid],
            "complexity": "normal",
            "review": True,
            "depends_on": dep,
        }
        for tid, dep in (("CHG-1.1", []), ("CHG-1.2", ["CHG-1.1"]), ("CHG-1.3", ["CHG-1.2"]))
    ],
    "criteria": [{"id": i, "text": t} for i, t in CRITERIA],
}

Q_DESIGN = "Should a person who declines an offer keep their place in line?"
A_DESIGN = "No: if they decline, they leave the waitlist."
Q_LEAD = "Offers last 24 h, ok?"
A_LEAD = "Yes, 24 hours."


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def later(hours: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + hours * 3600))


_tick = [0]


def agent(run, role, provider, state, detail=None, can_reply=False, active=True, task=None, **extra):
    """An entry of activity._agent (what `runs` and the designer's `agent` are made of)."""
    _tick[0] += 1
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + _tick[0]))
    row = {
        "kind": "agent",
        "run": run,
        "role": role,
        "provider": provider,
        "model": None,
        "label": None,
        "state": state,
        "status": "running" if active else "completed",
        "task": task,
        "since": now(),
        "last_activity": stamp,
        "detail": detail,
        "terminal": None,
        "active": active,
        "can_reply": can_reply,
        "event_at": stamp if can_reply else None,
    }
    row.update(extra)
    return row


def shown_agent(a):  # board._shown_agent
    if not a:
        return None
    keys = ("run", "role", "provider", "state", "status", "detail", "active", "last_activity", "can_reply", "event_at")
    return {k: a[k] for k in keys}


def mk(tid, state, reason=None, **extra):
    row = {
        "id": tid,
        "title": TITLES.get(tid, tid),
        "change": "CHG-1",
        "state": state,
        "reason": reason,
        "branch": None,
        "agent": None,
        "model": None,
        "reviewer": None,
        "reviewer_model": None,
        "liveness": None,
        "last_checkpoint": None,
        "minutes_since_checkpoint": None,
        "acceptance": {"verified": 0, "total": {"CHG-1.1": 2, "CHG-1.2": 2, "CHG-1.3": 1}.get(tid, 1)},
        "review_status": {},
        "review_diagnosis": None,
        "pull_request": None,
        "rework": [],
        "broken_link": False,
        "limit": None,
        "next_step": reason,
        "criteria": [],
        "checks": None,
        "review_details": [],
        "required_reviews": ["review"],
        "complexity": "normal",
        "attempts": 0,
        "started_at": None,
        "ci": None,
        "code_scanning": None,
        "merge_wait": None,
        "design_changed": False,
        "blocked_suggestion": None,
        "blocked_detail": None,
        "runs": [],
        "needs_you": False,
        "needs_text": None,
        "todo": False,
        "column": "planning",
        "can_resume": False,
        "can_relaunch": False,
        "can_cleanup": False,
        "can_continue": False,
        "sensitive": [],
        "approval_waiting": False,
        "attention": None,
        "lead_run": None,
        "updated_at": None,
        "merged_at": None,
        "category_approvals": [],
    }
    row.update(extra)
    return row


S: dict[str, Any] = {"ideas": [], "change": None, "tasks": [], "designer": None}
USAGE = [
    {
        "provider": "claude",
        "plan": "pro",
        "session": {"used_percent": 85, "resets_at": later(3)},
        "weekly": {"used_percent": 34, "resets_at": later(80)},
        "source": "orca",
        "as_of": now(),
        "usage_status": "ok",
    },
    {
        "provider": "codex",
        "session": None,
        "weekly": None,
        "source": None,
        "as_of": None,
        "usage_status": "not_available",
    },
    {
        "provider": "antigravity",
        "session": None,
        "weekly": None,
        "source": None,
        "as_of": None,
        "usage_status": "not_available",
    },
    {
        "provider": "grok",
        "session": None,
        "weekly": None,
        "source": None,
        "as_of": None,
        "usage_status": "not_available",
    },
]


def designer_attention(a):  # board._designer_asks
    if a and a["state"] == "asking":
        return {"kind": "needs_you", "text": "The designer asks you: " + a["detail"]}
    return None


def design_attention(c):  # board._change_attention
    if c["phase"] == "awaiting_approval":
        return {"kind": "design_ready", "text": "The design is ready: read it and approve it"}
    return None


def _why(code: str, who: str, text: str, since: str | None = None) -> dict[str, Any]:
    return {"code": code, "text": text, "msg": {"key": text}, "who": who, "next": "", "next_msg": None,
            "command": None, "since": since, "refs": [], "partial": False}


def change_why(c: dict[str, Any]) -> dict[str, Any]:
    """A plausible `why` for a staged change (the real board computes it in `swfactory.app.why`)."""
    phase = c.get("phase")
    if phase == "awaiting_approval":
        return _why("awaiting_approval", "person", "The design is ready: read it and approve it.")
    if phase == "in_design":
        return _why("designing", "agent", "The designer is working.")
    if phase == "done":
        return _why("change_done", "nobody", "All its tasks are merged.")
    return _why("tasks_moving", "agent", "Its tasks are moving.")


def idea_why(i: dict[str, Any], designer: dict[str, Any] | None) -> dict[str, Any]:
    """A plausible `why` for a staged idea."""
    if i.get("state") != "designing":
        return _why("idea_new", "person", "Design it when you are ready.")
    if designer and designer.get("state") == "asking":
        return _why("designer_asks", "person", "The designer asks: " + str(designer.get("detail") or ""))
    return _why("designing", "agent", "The designer is working.")


def with_card(item: dict[str, Any], why: dict[str, Any], kind: str, mode: str) -> dict[str, Any]:
    """`item` with the `why` and the `card` the real board would give it (`swfactory.domain.card`)."""
    from swfactory.domain import card as domain_card  # the scripts put src/ on sys.path first

    why = item.get("why") or why
    return {**item, "why": why, "card": item.get("card") or domain_card.card(why, mode, kind)}  # type: ignore[arg-type]


def staged_why(t: dict[str, Any]) -> dict[str, Any]:
    """A plausible `why` for a staged task (the real board computes it in `swfactory.app.why`)."""
    att, state = t.get("attention") or {}, t["state"]
    kind, text = att.get("kind"), att.get("text")
    if kind == "needs_you":
        code, who, text = "agent_asks", "person", text.replace("An agent asks you: ", "The agent asks: ")
    elif kind == "blocked":
        code, who = "blocked", "person"
    elif kind == "design_change_requested":
        code, who, text = "design_change_requested", "person", "Waiting for the design change."
    elif kind == "ready_to_merge":
        code, who, text = "ready_to_merge", "person", "Ready to merge: PR #12."
    elif state == "done":
        code, who, text = "done", "nobody", "Merged."
    elif state == "in_review":
        code, who, text = "review_running", "agent", "Review · round 1."
    elif state == "in_progress":
        code, who, text = "working", "agent", (t.get("last_checkpoint") or {}).get("text") or "Working."
    elif state == "ready":
        code, who, text = ("ready_to_start" if t.get("todo") else "not_queued"), "person", (
            "Ready to start." if t.get("todo") else "Ready; not in To do.")
    else:
        code, who, text = "waiting_dependency", "person", t.get("reason") or "Waiting."
    deps = re.findall(r"CHG-\d+\.\d+", t.get("reason") or "") if code == "waiting_dependency" else []
    return {"code": code, "text": text, "msg": {"key": text}, "who": who, "next": "", "next_msg": None,
            "command": None, "since": t.get("updated_at"), "refs": [{"type": "task", "id": d} for d in deps],
            "partial": False}


def board_json(state: dict[str, Any] = S):
    d = state["designer"]
    mode = (state.get("pilot") or {}).get("mode", "copilot")
    ideas = []
    for i in state["ideas"]:
        a = d if i["state"] == "designing" else None
        idea = {**i, "agent": shown_agent(a), "attention": designer_attention(a)}
        ideas.append(with_card(idea, idea_why(i, a), "idea", mode))
    changes = []
    for staged in [state["change"], *state.get("more_changes", [])]:  # more_: other features, already running
        if staged:
            c = dict(staged)
            c["attention"] = design_attention(c)
            changes.append(with_card(c, change_why(c), "change", mode))
    tasks = [with_card(t, staged_why(t), "task", mode) for t in [*state["tasks"], *state.get("more_tasks", [])]]
    return {
        "repo": "bookings-api",
        "path": "bookings-api",
        "base": "main",
        "generated_at": now(),
        "sources": {"claude": "ok", "codex": "ok", "antigravity": "unavailable", "grok": "unavailable"},
        "usage": USAGE,
        "counts": {
            "planning": sum(1 for item in (*changes, *ideas) if item["card"]["notify"]),
            "development": sum(1 for t in tasks if t["card"]["notify"]),
        },
        "ideas": ideas,
        "quick": [],
        "planning_error": None,
        "groups": [],
        "changes": changes,
        "rejected": [],
        "tasks": tasks,
        "approval_categories": [],
        "providers": {"installed": ["claude", "codex", "grok"], "agent": "claude", "reviewer": "codex"},
        "pilot": {"mode": "copilot", "paused": False, "max_running": 2, "max_running_source": "config",
                  "quota_threshold": 90, "running": 0, "next": None,
                  "engine": {"alive": True, "running": True, "last_tick_at": now(), "error": None},
                  "recent": []},
    }


def change(phase, tasks=(), proposed=()):
    critique = (
        {"status": "reviewed", "round": 1, "blockers": [], "reviewed_digest": "x", "current_digest": "x"}
        if phase == "awaiting_approval"
        else None
    )
    return {
        "id": "CHG-1",
        "title": "Waitlist for full rooms",
        "group": None,
        "phase": phase,
        "reapproval": False,
        "summary": "When a room is full, people join a waitlist.",
        "criteria_count": 3,
        "problems_count": 0,
        "tasks": list(tasks),
        "proposed": list(proposed),
        "rejection": None,
        "critique": critique,
        "critique_warnings": [],
        "agent": None,
        "revising": False,
        "path": ".factory/changes/CHG-1-waitlist/design.md",
    }


PROPOSED = [
    {"id": "CHG-1.1", "title": TITLES["CHG-1.1"], "depends_on": [], "complexity": "normal"},
    {"id": "CHG-1.2", "title": TITLES["CHG-1.2"], "depends_on": ["CHG-1.1"], "complexity": "normal"},
    {"id": "CHG-1.3", "title": TITLES["CHG-1.3"], "depends_on": ["CHG-1.2"], "complexity": "normal"},
]


def one(tid, state: dict[str, Any] = S):
    return next(t for t in state["tasks"] if t["id"] == tid)


def set_runs(t, *runs):
    t["runs"] = list(runs)
    t["needs_you"] = False
    t["needs_text"] = None


def post(route, body, state: dict[str, Any] = S):
    """The staged server side of each action the person can press."""
    ok: dict[str, Any] = {"ok": True, "data": {}, "warnings": []}
    if route == "/api/ideas/add":
        state["ideas"] = [
            {"id": "I-1", "title": body.get("title") or None, "text": body["text"], "created_at": now(),
             "state": "open", "designing": None}
        ]
    elif route == "/api/ideas/design":
        state["ideas"][0].update(
            state="designing",
            designing={"agent": body["agent"], "model": None, "run": "R-design", "started_at": now()},
        )
        state["designer"] = agent("R-design", "designer", "claude", "working")
        ok["data"] = {"message": "design started in claude"}
    elif route == "/api/changes/approve":
        state["change"] = change("approved", ["CHG-1.1", "CHG-1.2", "CHG-1.3"])
        state["tasks"] = [
            mk("CHG-1.1", "ready"),
            mk("CHG-1.2", "pending", "waiting for CHG-1.1 to be done"),
            mk("CHG-1.3", "pending", "waiting for CHG-1.2 to be done"),
        ]
    elif route == "/api/tasks/todo":
        one(body["task"], state).update(todo=True, column="todo")
    elif route == "/api/tasks/launch":
        state["change"]["phase"] = "in_development"
        t = one(body["task"], state)
        t.update(
            state="in_progress",
            column="in_progress",
            agent=body["agent"],
            reviewer=body["reviewer"],
            liveness="alive",
            started_at=now(),
            updated_at=now(),
            todo=False,
            branch="chg-1.1-add-waitlist-model-api",
            reason=None,
            next_step="implement",
            attempts=1,
        )
        set_runs(t, agent("R-lead", "lead", body["agent"], "working", task="CHG-1.1"))
    elif route == "/api/tasks/merge":
        one(body["task"], state).update(state="done", column="done", attention=None, merged_at=now(), updated_at=now())
    return ok


_EMPTY_TOKENS = {
    "roles": {
        "lead": {"tokens": None, "unknown": []},
        "helpers": {"tokens": None, "unknown": []},
        "reviewers": {"tokens": None, "unknown": []},
    },
    "total": {"tokens": None, "unknown": []},
}


def make_handler(
    page_html: str,
    *,
    state: dict[str, Any] = S,
    tokens: dict[str, dict[str, Any]] | None = None,
    timelines: dict[str, dict[str, Any]] | None = None,
):
    """Build a Playwright route handler serving the real board page with staged /api/* data."""
    tok_map = tokens or {}
    tl_map = timelines or {}

    def handle(route):
        req = route.request
        if not req.url.startswith(ORIGIN):
            return route.fulfill(status=200, content_type="text/html", body="<html></html>")  # never the network
        path, _, query = req.url[len(ORIGIN) :].partition("?")
        params = urllib.parse.parse_qs(query)
        if path == "/":
            return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=page_html)
        if path == "/api/board":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(board_json(state)))
        if path == "/api/design":
            body = {"id": "CHG-1", "title": "Waitlist for full rooms", "markdown": DESIGN, "summary": SUMMARY}
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        if path == "/api/tokens":
            task_id = (params.get("task") or [""])[0]
            body = tok_map.get(task_id, _EMPTY_TOKENS)
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        if path == "/api/timeline":
            task_id = (params.get("task") or [""])[0]
            body = tl_map.get(task_id, {"rounds": [], "truncated": False})
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        if req.method == "POST":
            body = json.loads(req.post_data or "{}")
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(post(path, body, state)))
        return route.fulfill(status=404, body="not found")

    return handle
