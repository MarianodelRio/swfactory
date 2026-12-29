from __future__ import annotations

import json

import pytest
from test_board import get, home, live, post, run_page  # noqa: F401
from test_claim_launch import orca_calls

from swfactory.board import collect, server
from swfactory.cli import spec as swcli
from swfactory.store import runs

DOM_HARNESS = """
const _els = {};
document.getElementById = (id) => _els[id] || (_els[id] = new Element("div"));
Element.prototype.addEventListener = function(ev, fn) { (this._on = this._on || {})[ev] = fn; };
Element.prototype.classList = { toggle() {}, add() {}, remove() {}, contains() { return false; } };
Element.prototype.showModal = function() { this.open = true; };
Element.prototype.close = function() { this.open = false; };
Element.prototype.focus = function() {};
Element.prototype.cloneNode = function() { return this; };
Element.prototype.contains = function(other) {
  if (other === this) return true;
  return (this.children || []).some((c) => c instanceof Element && c.contains(other));
};
Element.prototype.querySelector = function(sel) {
  const cls = sel.startsWith(".") ? sel.slice(1).split(".") : null;
  const walk = (node) => {
    if (!node || typeof node === "string") return null;
    if (cls && cls.every((c) => (node.className || "").split(/\\s+/).includes(c))) return node;
    for (const c of node.children || []) { const f = walk(c); if (f) return f; }
    return null;
  };
  return walk(this);
};
Element.prototype.querySelectorAll = function(sel) {
  const out = [];
  const walk = (node) => {
    if (!node || typeof node === "string") return;
    if (node.attrs && (node.attrs["data-key"] || node.attrs.id)) out.push(node);
    for (const c of node.children || []) walk(c);
  };
  walk(this);
  return out;
};
const findAnalyzeBtn = (root) => {
  if (!root || typeof root === "string") return null;
  if (root.tag === "BUTTON" && root.attrs.id === "analyze") return root;
  for (const c of root.children || []) { const f = findAnalyzeBtn(c); if (f) return f; }
  return null;
};
"""


def test_board_improve_start_validation_and_launch(live, fake_orca):  # noqa: F811
    url, token, _state = live
    status, data = post(url + server.IMPROVE_START, {}, token)
    assert status == 400 and data["error"]["code"] == "usage_error"

    status, data = post(url + server.IMPROVE_START, {"since": "2026-12-01", "all": True}, token)
    assert status == 400 and data["error"]["code"] == "usage_error"

    status, data = post(url + server.IMPROVE_START, {"all": "yes"}, token)
    assert status == 400 and data["error"]["code"] == "usage_error"

    status, data = post(url + server.IMPROVE_START, {"since": 123}, token)
    assert status == 400 and data["error"]["code"] == "usage_error"

    status, data = post(url + server.IMPROVE_START, {"since": "2026-12-01", "agent": "unknown"}, token)
    assert status == 400 and data["error"]["code"] == "usage_error"

    status, data = post(url + server.IMPROVE_START, {"since": "2026-12-01", "agent": "claude"}, token)
    assert status == 200 and data["ok"], data
    assert data["data"]["agent"] == "claude"
    assert len(orca_calls(fake_orca, "terminal create")) == 1

    status, data = post(url + server.IMPROVE_START, {"all": True, "agent": "claude"}, token)
    assert status == 409 and data["error"]["code"] == "improve_running"


def test_board_collect_analysis_states(project, store, home):  # noqa: F811
    ctx = swcli.task_context()

    # 1. none
    assert collect.collect(ctx, home)["analysis"] is None

    # 2. working
    run = runs.create(store.root, {"kind": "improve", "id": "repo"}, "analyst", "claude",
                      "/factory-improve --all", str(project.root), "Analyze usage", None, None)
    runs.update(store.root, run["id"], lambda r: r.update(
        status="running", agent_state="working", terminal={"opener": "orca", "ref": "term-1"},
    ))
    collected = collect.collect(ctx, home)
    assert collected["analysis"] is not None
    assert collected["analysis"]["agent"]["run"] == run["id"]
    assert collected["analysis"]["agent"]["active"] is True
    assert collected["analysis"]["agent"]["state"] == "working"
    assert collected["analysis"]["attention"] is None

    # 3. asking -> alert
    runs.record_event(store.root, run["id"], "Stop", {
        "session_id": "s1",
        "last_assistant_message": "Which issues should I file?",
    })
    collected = collect.collect(ctx, home)
    assert collected["analysis"]["agent"]["state"] == "asking"
    assert collected["analysis"]["attention"]["kind"] == "needs_you"

    # 3b. idle without question -> agent_stopped
    runs.record_event(store.root, run["id"], "Stop", {
        "session_id": "s1",
        "last_assistant_message": "Waiting for your next instruction.",
    })
    collected = collect.collect(ctx, home)
    assert collected["analysis"]["agent"]["state"] == "idle"
    assert collected["analysis"]["attention"]["kind"] == "agent_stopped"

    # 4. finished
    runs.update(store.root, run["id"], lambda r: r.update(
        status="finished", end_reason="stopped", ended_at="2026-12-20T10:00:00Z",
    ))
    collected = collect.collect(ctx, home)
    assert collected["analysis"]["agent"]["active"] is False
    assert collected["analysis"]["attention"] is None
    assert collected["analysis"]["last_at"] == "2026-12-20T10:00:00Z"


@pytest.mark.integration
def test_board_page_analyze_button_states(tmp_path):
    base_data = {
        "repo": "factory",
        "base": "main",
        "generated_at": "2026-12-24T12:00:00Z",
        "usage": [],
        "counts": {"planning": 0, "development": 0},
        "ideas": [],
        "quick": [],
        "groups": [],
        "changes": [],
        "rejected": [],
        "tasks": [],
        "approval_categories": [],
        "providers": {"installed": ["claude", "codex"], "agent": "claude", "reviewer": "codex"},
        "analysis": None,
    }

    # Snapshot hides Analyze inside Config
    run_page(tmp_path, DOM_HARNESS + f"""(() => {{
        use({json.dumps(base_data)});
        setConfigOpen(true);
        renderNow();
        if (findAnalyzeBtn($("config-drawer"))) throw new Error("snapshot must hide #analyze");
    }})();""", token="")

    # Idle: Analyze inside Config opens dialog with period choices + soft hint when < 8 tasks
    run_page(tmp_path, DOM_HARNESS + f"""(() => {{
        use({json.dumps(base_data)});
        setConfigOpen(true);
        renderNow();
        const btn = findAnalyzeBtn($("config-drawer"));
        if (!btn || !btn.textContent.includes("Analyze")) {{
            throw new Error("expected Analyze button: " + (btn && btn.textContent));
        }}
        btn._on.click();
        const dlg = $("dialog");
        if (!dlg.open) throw new Error("dialog should open");
        const text = dlg.textContent;
        for (const expected of ["Last 7 days", "Since a date", "All sessions", "Main checkout"]) {{
            if (!text.toLowerCase().includes(expected.toLowerCase())) throw new Error("missing in dialog: " + expected);
        }}
    }})();""", token="tok")

    # Working: Analyzing... with blue dot inside Config, opens dialog with Open terminal and Stop
    working_data = {
        **base_data,
        "analysis": {
            "agent": {"run": "repo-analyst-1", "role": "analyst", "provider": "claude",
                      "state": "working", "status": "running", "detail": None,
                      "active": True, "last_activity": None, "can_reply": False, "event_at": None},
            "attention": None,
            "last_at": "2026-12-24T11:50:00Z",
        },
    }
    run_page(tmp_path, DOM_HARNESS + f"""(() => {{
        use({json.dumps(working_data)});
        setConfigOpen(true);
        renderNow();
        const btn = findAnalyzeBtn($("config-drawer"));
        if (!btn || !btn.textContent.includes("Analyzing")) {{
            throw new Error("expected Analyzing...: " + (btn && btn.textContent));
        }}
        if (!btn.querySelector(".dot.blue")) throw new Error("expected blue dot");
        btn._on.click();
        const dlg = $("dialog");
        if (!dlg.open) throw new Error("expected status dialog on Analyzing click");
        if (!dlg.textContent.includes("Open terminal") || !dlg.textContent.includes("Stop")) {{
            throw new Error("expected Open terminal and Stop: " + dlg.textContent);
        }}
    }})();""", token="tok")

    # Asking: Analysis needs you with amber dot inside Config, enters alertItems/title, clicking calls api/terminal
    asking_data = {
        **base_data,
        "analysis": {
            "agent": {"run": "repo-analyst-1", "role": "analyst", "provider": "claude",
                      "state": "asking", "status": "running", "detail": "Which issues?",
                      "active": True, "last_activity": None, "can_reply": False, "event_at": None},
            "attention": {"kind": "needs_you", "text": "The analyst has a question for you"},
            "last_at": "2026-12-24T11:50:00Z",
        },
    }
    run_page(tmp_path, DOM_HARNESS + f"""(() => {{
        use({json.dumps(asking_data)});
        setConfigOpen(true);
        renderNow();
        if (!document.title.startsWith("(1)")) throw new Error("expected (1) in title: " + document.title);
        const btn = findAnalyzeBtn($("config-drawer"));
        if (!btn || !btn.textContent.includes("Analysis needs you")) {{
            throw new Error("expected Analysis needs you: " + (btn && btn.textContent));
        }}
        if (!btn.querySelector(".dot.amber")) throw new Error("expected amber dot");
        let posted = null;
        globalThis.fetch = async (url, opts) => {{
            posted = {{ url, body: JSON.parse(opts.body) }};
            const ok = JSON.stringify({{ ok: true, data: {{ message: "ok" }} }});
            return {{ ok: true, status: 200, headers: new Headers(),
                      text: async () => ok, json: async () => JSON.parse(ok) }};
        }};
        btn._on.click();
        if (!posted || posted.url !== "api/terminal" || posted.body.run !== "repo-analyst-1") {{
            throw new Error("expected api/terminal for analyst run, got: " + JSON.stringify(posted));
        }}
    }})();""", token="tok")
