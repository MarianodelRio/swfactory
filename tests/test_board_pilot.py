"""Tests for Pilot board actions, payload fields, and the Execution mode button/panel."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_board import get, home, live, post, run_page  # noqa: F401

from swfactory.app import pilot as app_pilot
from swfactory.app import task_context
from swfactory.app.task_context import Context
from swfactory.board import page as board_page
from swfactory.board import server
from swfactory.board import template as board_template
from swfactory.core.output import EXIT_USAGE, FactoryError
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore


def _write_config(root: Path, lead: str = "claude") -> None:
    factory_dir = root / ".factory"
    factory_dir.mkdir(parents=True, exist_ok=True)
    lead_line = f'lead = "{lead}"\n' if lead else 'lead = ""\n'
    (factory_dir / "config.toml").write_text(
        f"[agents]\n{lead_line}reviewer = \"codex\"\n\n[terminal]\nopen = \"tmux\"\n\n[pilot]\nmax_running = 3\n",
        encoding="utf-8",
    )


def test_set_mode_validates_and_persists_quota_threshold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_config(tmp_path, lead="claude")
    monkeypatch.setattr(task_context, "opener", lambda _ctx: SimpleNamespace(name="tmux"))
    ctx = Context(tmp_path, TaskStore(tmp_path / ".factory" / "state"))

    with pytest.raises(FactoryError) as low_exc:
        app_pilot.set_mode(ctx, "copilot", quota_threshold=49, changed_by="board")
    assert low_exc.value.exit_code == EXIT_USAGE

    with pytest.raises(FactoryError) as high_exc:
        app_pilot.set_mode(ctx, "copilot", quota_threshold=101, changed_by="board")
    assert high_exc.value.exit_code == EXIT_USAGE

    data, _ = app_pilot.set_mode(ctx, "autopilot", max_running=2, quota_threshold=75, confirm=True,
                                 changed_by="board")
    assert data["mode"] == "autopilot"
    assert data["max_running"] == 2
    assert data["max_running_source"] == "override"
    assert data["quota_threshold"] == 75
    saved = store_pilot.read(ctx.store.root)
    assert saved["quota_threshold"] == 75
    assert saved["changed_by"] == "board"


def test_board_payload_includes_last_tick_at(tmp_path: Path) -> None:
    _write_config(tmp_path, lead="claude")
    ctx = Context(tmp_path, TaskStore(tmp_path / ".factory" / "state"))
    store_pilot.write_holder(ctx.store.root, started_at="2026-12-27T10:00:00Z", last_tick_at="2026-12-27T10:05:00Z")
    cfg = json.loads(json.dumps({"agents": {"lead": "claude", "reviewer": "codex"}, "pilot": {"max_running": 3},
                                 "git": {"ci_fix": "once"}}))
    payload = app_pilot.board_payload(ctx, [], None, cfg, {"todo": []})
    assert payload["engine"]["last_tick_at"] == "2026-12-27T10:05:00Z"


def test_pilot_mode_and_pause_routes(live, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    url, token, state = live
    repo_root = state.parent.parent
    _write_config(repo_root, lead="claude")
    monkeypatch.setattr(task_context, "opener", lambda _ctx: SimpleNamespace(name="tmux"))

    status, body = post(url + server.PILOT_MODE.lstrip("/"), {"mode": "autopilot", "confirm": True, "max_running": 2,
                                                               "quota_threshold": 85}, token)
    assert status == 200, body
    assert body["data"]["mode"] == "autopilot"
    assert body["data"]["max_running"] == 2
    assert body["data"]["quota_threshold"] == 85
    assert store_pilot.read(state)["changed_by"] == "board"

    status, body = post(url + server.PILOT_PAUSE.lstrip("/"), {"paused": True}, token)
    assert status == 200, body
    assert body["data"]["paused"] is True
    assert store_pilot.read(state)["paused"] is True

    status, body = post(url + server.PILOT_PAUSE.lstrip("/"), {"paused": False}, token)
    assert status == 200, body
    assert body["data"]["paused"] is False

    post(url + server.PILOT_MODE.lstrip("/"), {"mode": "copilot"}, token)
    status, body = post(url + server.PILOT_MODE.lstrip("/"), {"mode": "autopilot"}, token)
    assert status == 409
    assert body["error"]["code"] == "confirm_required"

    status, body = post(url + server.PILOT_MODE.lstrip("/"),
                         {"mode": "autopilot", "confirm": True, "quota_threshold": 40}, token)
    assert status == 400
    assert body["error"]["code"] == "usage_error"

    status, body = post(url + server.PILOT_PAUSE.lstrip("/"), {}, token)
    assert status == 400
    assert body["error"]["code"] == "usage_error"


def test_pilot_mode_refuses_when_lead_missing(live, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    url, token, state = live
    repo_root = state.parent.parent
    _write_config(repo_root, lead="")
    monkeypatch.setattr(task_context, "opener", lambda _ctx: SimpleNamespace(name="tmux"))

    status, body = post(url + server.PILOT_MODE.lstrip("/"), {"mode": "autopilot", "confirm": True}, token)
    assert status == 409
    assert body["error"]["code"] == "lead_missing"
    assert "agent" in body["error"]["message"].lower()


def test_page_pilot_button_states_and_busy_polling(tmp_path: Path) -> None:
    html = board_page.page()
    assert 'id="pilot-btn"' in html
    assert 'id="pilot-panel"' in html

    run_page(tmp_path, """
if (BUSY_MS !== 2000) throw new Error("expected BUSY_MS === 2000, got " + BUSY_MS);

const baseData = (pilot) => ({ repo: "r", tasks: [], ideas: [], changes: [], counts: {}, pilot });

data = baseData({
  mode: "copilot", paused: false, max_running: 3, max_running_source: "config",
  quota_threshold: 90, running: 0,
  next: { task: null, code: "copilot", text: "Copilot: you start tasks and ask to merge",
          msg: { key: "Copilot: you start tasks and ask to merge", params: {} } },
  engine: { alive: true, running: true, last_tick_at: new Date().toISOString(), error: null },
  recent: [],
});
const btn = new Element("button");
pilotButton(btn);
if (!btn.textContent.includes("Copilot")) throw new Error("expected Copilot, got " + btn.textContent);
if (working()) throw new Error("copilot should not be busy");

data = baseData({
  mode: "autopilot", paused: false, max_running: 3, max_running_source: "config",
  quota_threshold: 90, running: 2,
  next: { task: "CHG-1.2", code: "ready_to_start", text: "CHG-1.2 — ready to start",
          msg: { key: "{task} — ready to start", params: { task: "CHG-1.2" } } },
  engine: { alive: true, running: true, last_tick_at: new Date().toISOString(), error: null },
  recent: [],
});
pilotButton(btn);
if (!btn.textContent.includes("Autopilot · 2/3")) throw new Error("expected Autopilot · 2/3, got " + btn.textContent);
if (!working()) throw new Error("active pilot should be busy");

data = baseData({
  mode: "autopilot", paused: true, max_running: 3, max_running_source: "config",
  quota_threshold: 90, running: 1,
  next: { task: null, code: "paused", text: "Paused", msg: { key: "Paused", params: {} } },
  engine: { alive: true, running: true, last_tick_at: new Date().toISOString(), error: null },
  recent: [],
});
pilotButton(btn);
if (!btn.textContent.includes("Paused")) throw new Error("expected Paused, got " + btn.textContent);
if (working()) throw new Error("paused pilot should not be busy");

data = baseData({
  mode: "autopilot", paused: false, max_running: 3, max_running_source: "config",
  quota_threshold: 90, running: 0,
  next: { task: null, code: "empty", text: "Nothing in To do", msg: { key: "Nothing in To do", params: {} } },
  engine: { alive: false, running: false, last_tick_at: null, error: null },
  recent: [],
});
pilotButton(btn);
if (!btn.textContent.includes("Engine stopped")) throw new Error("expected Engine stopped, got " + btn.textContent);
if (!btn.children.some((c) => c instanceof Element
    && c.className.includes("pilot-dot") && c.className.includes("red"))) {
  throw new Error("expected red dot when stopped");
}

data = baseData({
  mode: "copilot", paused: false, max_running: 3, max_running_source: "config",
  quota_threshold: 90, running: 0,
  next: { task: null, code: "copilot", text: "Copilot: you start tasks and ask to merge",
          msg: { key: "Copilot: you start tasks and ask to merge", params: {} } },
  engine: { alive: true, running: true, last_tick_at: null, error: "pilot.json is unreadable" },
  recent: [],
});
pilotButton(btn);
if (!btn.textContent.includes("Engine stopped")) {
  throw new Error("expected Engine stopped on error, got " + btn.textContent);
}
""")


def test_page_pilot_panel_controls_and_requests(tmp_path: Path) -> None:
    run_page(tmp_path, """
Element.prototype.addEventListener = function(ev, fn) { (this._on = this._on || {})[ev] = fn; };
Object.defineProperty(Element.prototype, "textContent", {
  get() { return this.children.map((c) => typeof c === "string" ? c : c.textContent).join(""); },
  set(v) { this.children = v === null || v === undefined ? [] : [String(v)]; },
});
const byIdMap = {};
const origGetById = document.getElementById;
document.getElementById = (id) => (byIdMap[id] || (byIdMap[id] = origGetById(id)));
const calls = [];
global.fetch = async (url, opts) => {
  calls.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
  if (url === "api/board") {
    return { ok: true, status: 200, headers: { get: () => "" }, text: async () => JSON.stringify(data) };
  }
  if (calls[calls.length - 1].body && calls[calls.length - 1].body.mode === "autopilot" && global._failLead) {
    return {
      ok: false, status: 409,
      json: async () => ({
        ok: false, error: { code: "lead_missing", message: "Autopilot needs to know which agent starts the tasks" },
      }),
    };
  }
  return { ok: true, status: 200, json: async () => ({ ok: true, data: {}, warnings: [] }) };
};

data = {
  repo: "r", tasks: [], ideas: [], changes: [], counts: {},
  pilot: {
    mode: "autopilot", paused: false, max_running: 2, max_running_source: "override",
    quota_threshold: 85, running: 1,
    next: { task: "CHG-1.2", code: "ready_to_start", text: "CHG-1.2 — ready to start",
            msg: { key: "{task} — ready to start", params: { task: "CHG-1.2" } } },
    engine: { alive: true, running: true, last_tick_at: new Date(Date.now() - 10000).toISOString(), error: null },
    recent: [
      { at: "2026-12-27T10:00:00Z", text: "Up to 2 at once.",
        msg: { key: "Up to {n} at once.", params: { n: 2 } } },
      { at: "2026-12-27T10:01:00Z", text: "Started CHG-1.1.",
        msg: { key: "Started {task}.", params: { task: "CHG-1.1" } } },
    ],
  },
};

const panel = h("div");
panel.replaceChildren(...pilotPanel());
const text = panel.textContent;
for (const expected of ["Copilot", "Autopilot",
                        "Autopilot: also merges when CI and reviews pass",
                        "Pause", "changed here", "Running · checked",
                        "Next: CHG-1.2 — ready to start", "Started CHG-1.1."]) {
  if (!text.includes(expected)) throw new Error("missing in panel: " + expected + "\\nGOT: " + text);
}

const walk = (n) => (typeof n === "string" ? [] : [n, ...(n.children || []).flatMap(walk)]);
const all = walk(panel);
const buttons = all.filter((e) => e.tag === "BUTTON");
const autoBtn = buttons.find((b) => b.textContent.includes("Autopilot"));
if (!autoBtn) throw new Error("Autopilot button missing");

const copilotBtn = buttons.find((b) => b.textContent.trim() === "Copilot");
await copilotBtn._on.click();
const pauseBtn = buttons.find((b) => b.textContent.trim() === "Pause");
await pauseBtn._on.click();

const inputs = all.filter((e) => e.tag === "INPUT");
if (inputs.length !== 2) throw new Error("expected 2 number inputs, got " + inputs.length);
inputs[0].value = "4";
await inputs[0]._on.change();
inputs[1].value = "75";
await inputs[1]._on.change();

const apiCalls = calls.filter((c) => c.url.startsWith("api/pilot/"));
if (apiCalls.length !== 4) throw new Error("expected 4 pilot API calls, got " + JSON.stringify(apiCalls));
if (apiCalls[0].url !== "api/pilot/mode" || apiCalls[0].body.mode !== "copilot") throw new Error("bad call 0");
if (apiCalls[1].url !== "api/pilot/pause" || apiCalls[1].body.paused !== true) throw new Error("bad call 1");
if (apiCalls[2].url !== "api/pilot/mode" || apiCalls[2].body.max_running !== 4) throw new Error("bad call 2");
if (apiCalls[3].url !== "api/pilot/mode" || apiCalls[3].body.quota_threshold !== 75) throw new Error("bad call 3");

data.pilot.mode = "copilot";
panel.replaceChildren(...pilotPanel());
const switchBtn = walk(panel).find((e) => e.tag === "BUTTON" && e.textContent.includes("Autopilot"));
// Autopilot: the first click only arms it, the second posts it with confirm
await switchBtn._on.click();
if (calls.filter((c) => c.url.startsWith("api/pilot/")).length !== 4) {
  throw new Error("one click must not switch to Autopilot");
}
if (!ui.armed["pilot:autopilot"]) throw new Error("the first click arms Autopilot");
await switchBtn._on.click();
const autoCall = calls.filter((c) => c.url.startsWith("api/pilot/")).at(-1);
if (autoCall.body.mode !== "autopilot" || autoCall.body.confirm !== true) {
  throw new Error("bad autopilot call " + JSON.stringify(autoCall));
}

const settle = () => new Promise((done) => setImmediate(done));
await settle();  // the click does not return its request
global._failLead = true;
ui.armed["pilot:autopilot"] = true;
await switchBtn._on.click();
await settle();
const toasts = $("toasts").children.map((t) => t.textContent);
if (!toasts.some((t) => t.includes("Autopilot needs to know which agent starts the tasks"))) {
  throw new Error("expected lead_missing toast, got " + JSON.stringify(toasts));
}
""", token="tok")


def test_pause_and_copilot_never_wait_for_the_click_lock() -> None:
    from swfactory.board.actions import pilot as pilot_actions

    assert not pilot_actions.PILOT_MODE.locked and not pilot_actions.PILOT_PAUSE.locked


def test_history_says_by_the_pilot() -> None:
    from swfactory.board import audit

    step = {"what": "Merged", "who": {"role": "person", "provider": None}}
    audit.attribute(step, {"via": "pilot"}, "claude")
    assert step["via"] == "pilot" and step["who"]["role"] == "pilot"
    assert 's.via === "pilot"' in board_template.template()


@pytest.mark.parametrize("mode", ["pilot", "manual"])
def test_an_unknown_stored_mode_is_invalid(tmp_path: Path, mode: str) -> None:
    (tmp_path / "pilot.json").write_text(json.dumps({"schema_version": 1, "mode": mode}), encoding="utf-8")
    state, error = store_pilot.load(tmp_path)
    assert error and state["mode"] == "copilot"
