from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from swfactory.board import page as board_page_mod
from swfactory.board import template as board_template


def test_team_tab_and_part_order() -> None:
    parts = list(board_template.PARTS)
    assert "js/team.js" in parts
    assert parts.index("js/team.js") < parts.index("js/boot.js")

    html = board_template.template()
    assert 'id="tab-team"' in html
    assert 'id="count-team"' in html
    assert 'data-view="team"' in html


def test_team_i18n_spanish_catalog() -> None:
    es = board_template.catalog("es")
    assert es["Team"] == "Equipo"
    assert es["Back to Team"] == "Volver a Equipo"
    assert es["Open in Team"] == "Abrir en Team" or es["Open in Team"] == "Abrir en Equipo"
    assert es["Open in Team"] == "Abrir en Equipo"
    assert "error:could_not_confirm" in es
    assert "error:reply_stale" in es
    assert "error:director_unavailable" in es


@pytest.mark.integration
def test_team_ui_flows_with_node_dom(tmp_path: Path) -> None:
    if not shutil.which("node"):
        pytest.skip("needs node")

    harness = r"""
class Node {}
class Element extends Node {
  constructor(tag) {
    super();
    this.tag = tag.toUpperCase();
    this.attrs = {};
    this.style = {};
    this.children = [];
    this.dataset = {};
    this.listeners = {};
    this.value = "";
    this.disabled = false;
    this.hidden = false;
    this.open = false;
    this.selectionStart = 0;
    this.selectionEnd = 0;
  }
  set className(v) { this.attrs.class = v; }
  get className() { return this.attrs.class || ""; }
  set id(v) { this.attrs.id = v; byId[v] = this; }
  get id() { return this.attrs.id || ""; }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      this.dataset[camel] = String(v);
    }
    if (k === "id") byId[String(v)] = this;
    if (k === "hidden") this.hidden = true;
    if (k === "disabled") this.disabled = true;
  }
  removeAttribute(k) {
    delete this.attrs[k];
    if (k === "hidden") this.hidden = false;
    if (k === "disabled") this.disabled = false;
  }
  getAttribute(k) { return this.attrs[k] ?? null; }
  append(...nodes) {
    for (const n of nodes.flat(Infinity)) {
      if (n !== null && n !== undefined && n !== false) {
        if (n instanceof Element) n.parentElement = this;
        this.children.push(n);
      }
    }
  }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  get lastChild() { return this.children[this.children.length - 1]; }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  dispatchEvent(ev) {
    ev.target = ev.target || this;
    ev.currentTarget = this;
    ev.preventDefault = ev.preventDefault || (() => {});
    ev.stopPropagation = ev.stopPropagation || (() => {});
    for (const fn of this.listeners[ev.type] || []) fn(ev);
  }
  click() {
    if (this.disabled) return;
    this.dispatchEvent({ type: "click" });
  }
  cloneNode() { return new Element(this.tag); }
  focus() { document.activeElement = this; this._focused = true; }
  blur() { if (document.activeElement === this) document.activeElement = null; }
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  contains(other) {
    if (other === this) return true;
    return this.children.some((c) => c instanceof Element && c.contains(other));
  }
  querySelectorAll(sel) {
    const out = [];
    const parts = sel.split(",").map((s) => s.trim());
    const match = (el) => parts.some((s) => {
      if (s === "[data-key]") return Boolean(el.attrs["data-key"]);
      if (s === "[id]") return Boolean(el.attrs.id);
      if (s === ".tab") return (el.attrs.class || "").split(/\s+/).includes("tab");
      if (s === "[data-at]") return Boolean(el.attrs["data-at"]);
      return false;
    });
    const walk = (n) => {
      for (const c of n.children || []) {
        if (c instanceof Element) { if (match(c)) out.push(c); walk(c); }
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
  get textContent() { return this.children.map((c) => typeof c === "string" ? c : c.textContent).join(""); }
  set textContent(v) { this.children = v === null || v === undefined ? [] : [String(v)]; }
}

const byId = {};
for (const id of [
  "drawer", "config-drawer", "config-btn", "banner", "main", "repo",
  "pilot", "pilot-btn", "pilot-panel", "pause-btn", "quick", "quick-btn", "quick-panel",
  "search-bar", "search", "search-clear", "tabs",
  "tab-planning", "count-planning", "tab-development", "count-development", "tab-team", "count-team",
  "activity", "activity-btn", "activity-panel", "dialog", "toasts"
]) {
  byId[id] = new Element(id.startsWith("tab-") ? "button" : "div");
  byId[id].id = id;
}
byId["tab-planning"].dataset.view = "planning";
byId["tab-development"].dataset.view = "development";
byId["tab-team"].dataset.view = "team";
byId["tabs"].append(byId["tab-planning"], byId["tab-development"], byId["tab-team"]);

let isPhone = false;
let phoneListeners = [];
global.setInterval = () => 1;
global.setTimeout = () => 1;
global.clearTimeout = () => {};
const winListeners = {};
global.window = {
  scrollTo: () => {},
  matchMedia: (q) => ({
    get matches() { return q.includes("600px") ? isPhone : false; },
    addEventListener: (_e, fn) => { if (q.includes("600px")) phoneListeners.push(fn); },
  }),
  addEventListener: (e, fn) => { (winListeners[e] ||= []).push(fn); },
};
const docListeners = {};
global.document = {
  activeElement: null,
  hidden: false,
  title: "swfactory",
  documentElement: { dataset: { theme: "light" } },
  body: {
    classList: {
      _set: new Set(),
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
      contains(c) { return this._set.has(c); },
      toggle(c, on) { if (on) this._set.add(c); else this._set.delete(c); },
    },
  },
  getElementById: (id) => byId[id] || (byId[id] = new Element("div")),
  querySelectorAll: (sel) => byId["tabs"].querySelectorAll(sel),
  createElement: (t) => new Element(t),
  createElementNS: (_ns, t) => new Element(t),
  createTextNode: (t) => String(t),
  addEventListener: (e, fn) => { (docListeners[e] ||= []).push(fn); },
};
global.SYSTEM_DARK = { matches: false, addEventListener: () => {} };
global.THEME_KEY = "swfactory.theme";
global.savedTheme = () => null;
global.localStorage = { getItem: () => null, setItem: () => {} };
global.navigator = { clipboard: { writeText: (t) => { global._copied = t; return Promise.resolve(); } } };
global.location = { hash: "" };
const histStack = ["#planning"];
let histIdx = 0;
global.history = {
  replaceState: (_s, _t, url) => { global.location.hash = url; histStack[histIdx] = url; },
  pushState: (_s, _t, url) => {
    global.location.hash = url;
    histStack.splice(histIdx + 1);
    histStack.push(url);
    histIdx++;
  },
  back: () => {
    if (histIdx > 0) {
      histIdx--;
      global.location.hash = histStack[histIdx];
      (winListeners.popstate || []).forEach((fn) => fn());
    }
  },
  forward: () => {
    if (histIdx < histStack.length - 1) {
      histIdx++;
      global.location.hash = histStack[histIdx];
      (winListeners.popstate || []).forEach((fn) => fn());
    }
  },
};
global.requestAnimationFrame = (fn) => { Promise.resolve().then(fn); return 1; };
global.fetch = () => Promise.resolve({ ok: true, status: 304, headers: { get: () => "" } });
"""

    checks = r"""
const assert = (cond, msg) => { if (!cond) throw new Error(msg); };
const findAll = (root, pred) => {
  const out = [];
  const walk = (n) => {
    if (!n || typeof n === "string") return;
    if (pred(n)) out.push(n);
    for (const c of n.children || []) walk(c);
  };
  walk(root);
  return out;
};
const findByKey = (root, k) => findAll(root, (n) => n.attrs && n.attrs["data-key"] === k)[0] || null;
const findBtn = (root, text) => findAll(root, (n) => n.tag === "BUTTON" && n.textContent.includes(text))[0] || null;

const boardSnapshot = () => ({
  repo: "demo",
  providers: { installed: ["claude", "codex"], agent: "claude", reviewer: "codex" },
  changes: [{ id: "CHG-0012", title: "Import preview", phase: "awaiting_approval",
    idea: "IDEA-1", tasks: ["CHG-0012-01"],
    agent: { agent: "claude", active: true, state: "asking", run_id: "R-102" },
    card: { state: "Needs you", state_msg: null, cause: null, cause_msg: null, button: null, notify: false } }],
  ideas: [{ id: "IDEA-1", title: "Better imports", text: "Preview rows", state: "designing",
    agent: { agent: "claude", active: true, state: "asking", run_id: "R-102" },
    card: { state: "Designing", state_msg: null, cause: null, cause_msg: null, button: null, notify: false } }],
  tasks: [{
    id: "CHG-0012-01", change: "CHG-0012", title: "Update import preview", state: "in_progress", column: "development",
    agent: "codex", reviewer: "claude", todo: true, acceptance: { verified: 0, total: 1 },
    card: { state: "Asking", state_msg: null, cause: null, cause_msg: null, button: null, notify: false },
    runs: [
      { kind: "agent", id: "R-101", role: "lead", provider: "codex", state: "asking", active: true },
      { kind: "agent", id: "R-105", role: "reviewer", provider: "claude", state: "working", active: true },
    ],
  }],
  counts: { planning: 0, development: 0, team: 2 },
  team: {
    runs: [
      {
        id: "R-101", role: "lead", provider: "codex", model: null, title: "Update import preview",
        subject: { kind: "task", id: "CHG-0012-01" }, liveness: "alive", state: "asking",
        attention: { code: "asking", since: "2027-01-02T18:55:00Z" }, terminal: "focus", message_mode: "reply",
      },
      {
        id: "R-102", role: "designer", provider: "claude", model: "sonnet", title: "Import preview",
        subject: { kind: "idea", id: "IDEA-1" }, liveness: "alive", state: "asking",
        attention: { code: "asking", since: "2027-01-02T18:56:00Z" }, terminal: "manual", message_mode: "reply",
      },
      {
        id: "R-103", role: "lead", provider: "claude", model: null, title: "Working task",
        subject: { kind: "task", id: "CHG-0012-02" }, liveness: "alive", state: "working",
        attention: null, terminal: "focus", message_mode: "note",
      },
    ],
    kpis: {
      prs_merged_7d: { value: 4, as_of: "2027-01-02T19:00:00Z", status: "current" },
      agents_running_now: 3,
    },
  },
});

const detailsByRun = {
  "R-101": {
    run: boardSnapshot().team.runs[0],
    expect: "v1:03d2aca2",
    question: "Should the preview include <script>invalid</script> rows?",
    latest_excerpt: "The preview now shows the parsed rows.",
    reply_excerpts: [{ at: "2027-01-02T18:50:00Z", text: "Include the row number." }],
    task_notes: [{ at: "2027-01-02T18:40:00Z", text: "Keep the existing error wording.", receipt: "handed_over" }],
  },
  "R-102": {
    run: boardSnapshot().team.runs[1],
    expect: "v1:deadbeef",
    question: "Approve columns?",
    latest_excerpt: null,
    reply_excerpts: [],
    task_notes: [],
  },
  "R-103": {
    run: boardSnapshot().team.runs[2],
    expect: "v1:cafe1234",
    question: null,
    latest_excerpt: "Running tests",
    reply_excerpts: [],
    task_notes: [{ at: "2027-01-02T18:45:00Z", text: "Check imports", receipt: "queued_for_checkpoint" }],
  },
  "R-201": {
    run: {
      id: "R-201", role: "director", provider: "claude", model: "opus", title: "Director",
      subject: { kind: "director", id: "repo" }, liveness: "finished", state: "idle",
      attention: null, terminal: "none", message_mode: "director",
    },
    expect: null,
    question: null,
    latest_excerpt: "CHG-0012 is awaiting approval.",
    reply_excerpts: [{ at: "2027-01-02T19:01:00Z", text: "What is holding up CHG-0012?" }],
    task_notes: [],
  },
};

(async () => {
  const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };
  const fetched = [];
  let boardState = boardSnapshot();
  let boardStatus = 200;
  let nextPostHandler = null;
  let delayRun = null;

  global.fetch = (url, opts = {}) => {
    fetched.push({ url, opts });
    if (url === "api/board") {
      if (boardStatus === 304) return Promise.resolve({ ok: false, status: 304, headers: { get: () => "" } });
      return Promise.resolve({
        ok: true, status: 200, headers: { get: () => '"etag1"' },
        text: () => Promise.resolve(JSON.stringify(boardState)),
      });
    }
    if (url.startsWith("api/team/run?run=")) {
      const id = decodeURIComponent(url.split("run=")[1]);
      if (delayRun && delayRun.id === id) return delayRun.promise;
      if (!detailsByRun[id]) {
        return Promise.resolve({
          ok: false, status: 404, headers: { get: () => "" },
          text: () => Promise.resolve(JSON.stringify({ code: "run_not_found", error: "Run not found." })),
        });
      }
      return Promise.resolve({
        ok: true, status: 200, headers: { get: () => "" },
        text: () => Promise.resolve(JSON.stringify(detailsByRun[id])),
      });
    }
    if (opts.method === "POST" && nextPostHandler) {
      return nextPostHandler(url, JSON.parse(opts.body));
    }
    return Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve({ ok: true, data: {}, warnings: [] }),
    });
  };

  // 1. Initial load & switch to Team tab via keyboard ("3")
  await fetchBoard();
  renderNow();
  assert(byId["tab-team"], "tab-team must exist");
  assert(byId["count-team"].textContent === "2", "count-team should show 2");

  // Switch to team
  switchView("team");
  renderNow();
  assert(global.location.hash === "#team", "hash should be #team, got " + global.location.hash);
  assert(byId["search-bar"].hidden === true, "search-bar should be suppressed in Team");
  assert(byId["main"].textContent.includes("Pull requests merged (last 7 days)"), "KPI label missing");
  assert(byId["main"].textContent.includes("4"), "KPI value 4 missing");
  assert(byId["main"].textContent.includes("Agents running now"), "Agents running now missing");
  assert(byId["main"].textContent.includes("Select a run"), "Desktop empty detail missing");
  assert(byId["main"].textContent.includes("Needs you"), "Needs you group missing");
  assert(byId["main"].textContent.includes("Other runs"), "Other runs group missing");
  assert(findBtn(byId["main"], "Ask Director"), "Ask Director button missing");

  // 2. Select R-101, verify pushState, focus, token header, detail rendering, and literal text
  const r101Btn = findByKey(byId["main"], "team-run:R-101");
  assert(r101Btn, "R-101 row button missing");
  r101Btn.click();
  await flush();
  renderNow();
  assert(global.location.hash === "#team/R-101", "hash should be #team/R-101");
  assert(byId["team-detail-heading"] && byId["team-detail-heading"]._focused, "detail heading should be focused");
  const runFetch = fetched.find((f) => f.url === "api/team/run?run=R-101");
  assert(runFetch && runFetch.opts.headers["X-Swfactory-Token"] === "tok-test", "detail fetch must send token");
  assert(byId["main"].textContent.includes("<script>invalid</script>"), "question must render as literal text");
  assert(byId["main"].textContent.includes("Handed over"), "task note receipt Handed over missing");

  // 3. Board 304 still refreshes selected run detail
  const prevRunFetches = fetched.filter((f) => f.url === "api/team/run?run=R-101").length;
  boardStatus = 304;
  await fetchBoard();
  await Promise.resolve();
  const afterRunFetches = fetched.filter((f) => f.url === "api/team/run?run=R-101").length;
  assert(afterRunFetches > prevRunFetches, "304 poll must still refresh selected run detail");
  boardStatus = 200;

  // 4. Draft preservation across navigation, polling, and failed/could_not_confirm submit
  const replyInput = findByKey(byId["main"], "team-compose:reply:R-101");
  assert(replyInput, "reply textarea missing");
  replyInput.value = "Include invalid rows.";
  replyInput.dispatchEvent({ type: "input", target: replyInput });
  replyInput.focus();
  replyInput.setSelectionRange(5, 5);

  // Simulate poll re-render preserving focus and cursor
  renderNow();
  const replyInputAfter = findByKey(byId["main"], "team-compose:reply:R-101");
  assert(replyInputAfter.value === "Include invalid rows.", "draft must survive re-render");
  assert(global.document.activeElement === replyInputAfter, "focus must be preserved");
  assert(replyInputAfter.selectionStart === 5, "cursor must be preserved");

  // Simulate could_not_confirm (network failure) -> draft preserved, refresh required
  nextPostHandler = () => Promise.reject(new Error("network down"));
  const sendBtn = findByKey(byId["main"], "team-send:reply:R-101");
  assert(sendBtn, "reply send button missing");
  sendBtn.click();
  await flush();
  renderNow();
  const draftAfterFail = findByKey(byId["main"], "team-compose:reply:R-101");
  assert(draftAfterFail.value === "Include invalid rows.", "draft must be preserved on could_not_confirm");
  assert(byId["main"].textContent.includes("Could not confirm"), "Could not confirm receipt/error must show");

  // Successful reply -> session_resumed clears unchanged draft
  nextPostHandler = (url, body) => {
    assert(url === "api/team/reply", "expected api/team/reply");
    assert(body.run === "R-101" && body.expect === "v1:03d2aca2", "expected run and expect");
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
      ok: true, status: 200,
      data: { run: "R-101", receipt: "session_resumed", new_run: null, command: null }, warnings: [],
    }),
    });
  };
  findByKey(byId["main"], "team-send:reply:R-101").click();
  await flush();
  renderNow();
  const cleared = findByKey(byId["main"], "team-compose:reply:R-101");
  assert(cleared.value === "", "unchanged draft must clear after session_resumed");
  assert(byId["main"].textContent.includes("Session resumed"), "Session resumed receipt must show");

  // 5. run_manually receipt -> selects new_run and shows copyable command
  const r102Btn = findByKey(byId["main"], "team-run:R-102");
  r102Btn.click();
  await flush();
  renderNow();
  const r102Input = findByKey(byId["main"], "team-compose:reply:R-102");
  r102Input.value = "Yes, approve";
  r102Input.dispatchEvent({ type: "input", target: r102Input });
  nextPostHandler = () => Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({
      ok: true, status: 200,
      data: { run: "R-102", receipt: "run_manually", new_run: "R-109", command: "codex resume abc" }, warnings: [],
    }),
  });
  detailsByRun["R-109"] = {
    ...detailsByRun["R-102"], run: { ...detailsByRun["R-102"].run, id: "R-109", terminal: "manual" },
  };
  findByKey(byId["main"], "team-send:reply:R-102").click();
  await flush();
  renderNow();
  assert(global.location.hash === "#team/R-109", "run_manually must select new_run R-109, got " + global.location.hash);
  assert(byId["main"].textContent.includes("codex resume abc"), "manual command must be shown");

  // 6. Browser Back/Forward support
  global.history.back();
  assert(global.location.hash === "#team/R-102", "Back should return to #team/R-102");

  // 7. First-turn Director (#team/director) -> director_starting -> selects R-201
  findBtn(byId["main"], "Ask Director").click();
  renderNow();
  assert(global.location.hash === "#team/director", "should navigate to #team/director");
  const dirInput = findByKey(byId["main"], "team-compose:director:new");
  assert(dirInput, "first-turn director textarea missing");
  dirInput.value = "What is holding up CHG-0012?";
  dirInput.dispatchEvent({ type: "input", target: dirInput });
  nextPostHandler = (url, body) => {
    assert(url === "api/team/director" && body.run === null, "first-turn director must send run: null");
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        ok: true, status: 200,
        data: { run: null, receipt: "director_starting", new_run: "R-201", command: null }, warnings: [],
      }),
    });
  };
  findByKey(byId["main"], "team-send:director:new").click();
  await flush();
  renderNow();
  assert(global.location.hash === "#team/R-201", "director_starting must select R-201");

  // 8. Phone width: list or detail exclusively, Back to Team returns to list
  isPhone = true;
  setPhone();
  renderNow();
  assert(!findByKey(byId["main"], "team-run:R-101"), "phone detail must hide roster");
  const backBtn = findBtn(byId["main"], "Back to Team");
  assert(backBtn, "Back to Team button missing on phone");
  backBtn.click();
  renderNow();
  assert(global.location.hash === "#team", "Back to Team must return to #team");
  assert(findByKey(byId["main"], "team-run:R-101"), "phone list must show roster");
  isPhone = false;
  setPhone();

  // 9. Reciprocal drawer links: task, idea, change (change links designer even when subject is idea)
  openChange("CHG-0012");
  renderNow();
  const openTeamFromChange = findBtn(byId["drawer"], "Open in Team");
  assert(openTeamFromChange, "change drawer must have Open in Team link for designer R-102");
  openTeamFromChange.click();
  renderNow();
  assert(!global.document.body.classList.contains("drawer-open"), "Open in Team must close drawer");
  assert(global.location.hash === "#team/R-102", "Open in Team from change must open R-102");

  openTask("CHG-0012-01");
  renderNow();
  assert(findBtn(byId["drawer"], "Open in Team"), "task drawer must have Open in Team link");
  closeDrawer();

  openIdea("IDEA-1");
  renderNow();
  assert(findBtn(byId["drawer"], "Open in Team"), "idea drawer must have Open in Team link");
  closeDrawer();

  // 9b. Note composer (queued_for_checkpoint) and reply_stale error preserving draft
  selectTeamRun("R-103");
  await flush();
  renderNow();
  const noteInput = findByKey(byId["main"], "team-compose:note:R-103");
  assert(noteInput, "note textarea missing for R-103");
  noteInput.value = "Check imports";
  noteInput.dispatchEvent({ type: "input", target: noteInput });
  nextPostHandler = () => Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({
      ok: true, status: 200,
      data: { run: "R-103", receipt: "queued_for_checkpoint", new_run: null, command: null }, warnings: [],
    }),
  });
  findByKey(byId["main"], "team-send:note:R-103").click();
  await flush();
  renderNow();
  assert(byId["main"].textContent.includes("Queued for checkpoint"), "Queued for checkpoint receipt missing");

  // 9c. Stale/unknown run link shows unavailable detail with Back to Team
  global.location.hash = "#team/R-999";
  route();
  await flush();
  renderNow();
  assert(byId["main"].textContent.includes("This run is unavailable"), "unknown run should show unavailable");
  assert(findBtn(byId["main"], "Back to Team"), "unavailable run must have Back to Team");

  // 10. Unavailable KPIs & missing team property
  boardState = {
    ...boardSnapshot(),
    team: {
      runs: [],
      kpis: { prs_merged_7d: { value: null, as_of: null, status: "unavailable" }, agents_running_now: 0 },
    },
  };
  await fetchBoard();
  switchView("team");
  renderNow();
  assert(byId["main"].textContent.includes("—"), "unavailable KPI should show dash");

  boardState = { ...boardSnapshot(), team: undefined };
  await fetchBoard();
  renderNow();
  assert(byId["main"].textContent.includes("Unavailable"), "missing team property should render Unavailable");

  console.log("ALL TEAM UI TESTS PASSED");
})();
"""

    html = board_page_mod.page(lang="en", token="tok-test")
    script_match = html.rsplit("<script>\n", 1)[1].rsplit("\n</script>", 1)[0]
    full_js = harness + "\n" + script_match + "\n" + checks
    js_file = tmp_path / "team_ui_test.js"
    js_file.write_text(full_js, encoding="utf-8")
    proc = subprocess.run(["node", str(js_file)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "ALL TEAM UI TESTS PASSED" in proc.stdout
