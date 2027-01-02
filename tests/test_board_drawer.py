from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from board_page_support import run_page_batch

from swfactory.board import page as board_page_mod


@pytest.mark.integration
def test_drawer_timeline_tokens_route_unreachable_phone_focus_and_provider_fallback(tmp_path: Path) -> None:
    """Covers the board JS regressions in issue #400."""
    if not shutil.which("node"):
        pytest.skip("needs node")
    dom_and_checks = """
class Node {}
class Element extends Node {
  constructor(tag) { super(); this.tag = tag.toUpperCase(); this.attrs = {}; this.style = {}; this.children = [];
    this.dataset = {}; }
  set className(v) { this.attrs.class = v; }
  get className() { return this.attrs.class || ""; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  append(...nodes) {
    for (const n of nodes.flat(Infinity)) {
      if (n !== null && n !== undefined && n !== false) this.children.push(n);
    }
  }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  get lastChild() { return this.children[this.children.length - 1]; }
  addEventListener() {}
  cloneNode() { return new Element(this.tag); }
  focus() { document.activeElement = this; this._focused = true; }
  contains(other) {
    if (other === this) return true;
    return this.children.some((c) => c instanceof Element && c.contains(other));
  }
  querySelectorAll(sel) {
    const match = (el) => sel.split(",").some((s) => {
      s = s.trim();
      if (s === "[data-key], [id]" || s === "[data-key]") {
        return el.attrs["data-key"] || (s.includes("[id]") && el.attrs.id);
      }
      return false;
    });
    const out = [];
    const walk = (n) => {
      for (const c of n.children || []) {
        if (c instanceof Element) { if (match(c)) out.push(c); walk(c); }
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) {
    const walk = (n, want) => {
      for (const c of n.children || []) {
        if (!(c instanceof Element)) continue;
        if (want === "button" && c.tag === "BUTTON") return c;
        if (want === ".d-top button[aria-label]" && c.tag === "BUTTON" && c.attrs["aria-label"]) return c;
        const hit = walk(c, want);
        if (hit) return hit;
      }
      return null;
    };
    return walk(this, sel);
  }
  get textContent() { return this.children.map((c) => typeof c === "string" ? c : c.textContent).join(""); }
  set textContent(v) { this.children = v === null || v === undefined ? [] : [String(v)]; }
}
const byId = {};
for (const id of ["drawer", "config-drawer", "config-btn", "banner", "main", "repo",
                  "pilot", "pilot-btn", "pilot-panel", "pause-btn", "quick", "quick-btn", "quick-panel",
                  "search-bar", "search", "search-clear",
                  "tab-planning", "count-planning", "tab-development", "count-development", "activity", "activity-btn",
                  "activity-panel", "dialog"]) {
  byId[id] = new Element("div");
  byId[id].attrs.id = id;
}
global.setInterval = () => 1;
global.setTimeout = () => 1;
global.clearTimeout = () => {};
global.window = { matchMedia: () => ({ matches: false, addEventListener: () => {} }), addEventListener: () => {} };
global.document = {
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
  querySelectorAll: () => [],
  createElement: (t) => new Element(t),
  createElementNS: (_ns, t) => new Element(t),
  createTextNode: (t) => String(t),
  addEventListener: () => {},
};
global.SYSTEM_DARK = { matches: false, addEventListener: () => {} };
global.THEME_KEY = "swfactory.theme";
global.savedTheme = () => null;
global.localStorage = { getItem: () => null, setItem: () => {} };
global.location = { hash: "" };
global.history = { replaceState: () => {} };
global.requestAnimationFrame = () => 1;
global.fetch = () => Promise.resolve({ ok: true, status: 304 });
"""
    checks = """
const mkCard = (state) => ({ state, state_msg: null, cause: null, cause_msg: null, button: null, notify: false });
const findBtns = (n) => !n || typeof n === "string" ? []
  : (n.tag === "BUTTON" ? [n] : []).concat(...n.children.map(findBtns));

(async () => {
  // 3. Board unreachable on first load (data is null, first fetchBoard fails)
  fetch = () => Promise.reject(new Error("connect ECONNREFUSED"));
  await fetchBoard();
  if (byId.banner.hidden || !byId.banner.textContent.includes("Could not refresh the board")) {
    throw new Error("item 3: expected unreachable banner, got: " + JSON.stringify(byId.banner.textContent));
  }

  const task1 = {
    id: "CHG-1.1", change: "CHG-1", title: "Ready task", state: "ready", column: "planning",
    agent: "claude", reviewer: "codex", todo: false, card: mkCard("To do"), acceptance: { verified: 0, total: 1 },
    runs: [{ kind: "agent", run: "R-1", role: "lead", provider: "claude", state: "working", active: true }],
  };
  const task2 = {
    id: "CHG-1.2", change: "CHG-1", title: "Todo task", state: "ready", column: "todo",
    agent: "claude", reviewer: "codex", todo: true, card: mkCard("To do"),
    acceptance: { verified: 0, total: 1 }, runs: [],
  };
  const chg1 = { id: "CHG-1", title: "Change 1", phase: "ready", tasks: ["CHG-1.1", "CHG-1.2"],
    card: mkCard("To do") };
  use({
    repo: "demo",
    providers: { installed: ["codex"], agent: "claude", reviewer: "claude" },
    changes: [chg1],
    tasks: [task1, task2],
    counts: { planning: 0, development: 0 },
  });

  // 1. Task history and token costs update when ui.timelines / ui.tokens change
  ui.drawer = { kind: "task", id: "CHG-1.1" };
  ui.timelines["CHG-1.1"] = { loading: true };
  ui.open.add("tok:CHG-1.1");
  ui.tokens["CHG-1.1"] = { loading: true };
  renderDrawer();
  if (!byId.drawer.textContent.includes("Loading…")) {
    throw new Error("item 1: expected initial Loading…");
  }
  ui.timelines["CHG-1.1"] = {
    rounds: [{ round: 1, label: "Round 1", steps: [{ what: "Started work", tone: "green" }] }],
  };
  ui.tokens["CHG-1.1"] = {
    roles: {
      lead: { tokens: { new: 123, cached: 0, written: 0, output: 45 } },
      helpers: {},
      reviewers: {},
    },
    total: { tokens: { new: 123, cached: 0, written: 0, output: 45 } },
  };
  renderDrawer();
  if (!byId.drawer.textContent.includes("Started work")) {
    throw new Error("item 1: timeline stayed on Loading…: " + byId.drawer.textContent);
  }
  if (!byId.drawer.textContent.includes("123")) {
    throw new Error("item 1: tokens stayed on Loading…: " + byId.drawer.textContent);
  }

  // 2. Opening a task from a link (#CHG-1.2) calls openTask so history is fetched
  closeDrawer();
  const fetchedUrls = [];
  fetch = (url) => {
    fetchedUrls.push(String(url));
    return Promise.resolve({
      ok: true, status: 200,
      text: async () => JSON.stringify({ rounds: [], roles: { lead: {}, helpers: {}, reviewers: {} }, total: {} }),
    });
  };
  location.hash = "#CHG-1.2";
  route();
  if (!fetchedUrls.some((u) => u.includes("api/timeline?task=CHG-1.2"))) {
    throw new Error("item 2: route() did not fetch timeline for #CHG-1.2: " + JSON.stringify(fetchedUrls));
  }

  // 4. Phone: Send to To do / Move back to Planning are not desk-only
  const prevPhone = phone;
  phone = true;
  const featNode = featureRow(chg1);
  const featSendBtn = findBtns(featNode).find((b) => b.textContent.includes("Send") && b.textContent.includes("To do"));
  if (!featSendBtn || featSendBtn.className.split(/\\s+/).includes("desk")) {
    throw new Error("item 4: featureRow Send to To do button missing or has desk class");
  }
  const drawerPlan = taskDrawer(task1);
  const drawerSendBtn = findBtns(drawerPlan).find((b) => b.textContent === "Send to To do");
  if (!drawerSendBtn || drawerSendBtn.className.split(/\\s+/).includes("desk")) {
    throw new Error("item 4: drawer Send to To do button missing or has desk class");
  }
  const drawerTodo = taskDrawer(task2);
  const drawerBackBtn = findBtns(drawerTodo).find((b) => b.textContent === "Move back to Planning");
  if (!drawerBackBtn || drawerBackBtn.className.split(/\\s+/).includes("desk")) {
    throw new Error("item 4: drawer Move back to Planning button missing or has desk class");
  }
  phone = prevPhone;

  // 5. Keyboard: opening drawer moves focus from card behind it into drawer
  closeDrawer();
  const cardEl = new Element("div");
  cardEl.dataset = { key: "card:CHG-1.1" };
  document.activeElement = cardEl;
  openTask("CHG-1.1");
  if (!byId.drawer.contains(document.activeElement)) {
    throw new Error("item 5: focus stayed outside drawer after openTask");
  }

    // 6. Launch dialog: when configured agent/reviewer is not installed, falls back to installed
  const values = {};
  providerForm(values, true);
  if (values.agent !== "codex" || values.reviewer !== "codex") {
    throw new Error("item 6: expected codex fallback, got: " + JSON.stringify(values));
  }

  // 7. Deferred criteria: heading includes "in CI" and deferred item has its own marker and title
  const ciTask = {
    id: "CHG-1.3", change: "CHG-1", title: "CI task", state: "to_merge", column: "in_review",
    card: mkCard("Ready to merge"),
    acceptance: { verified: 1, deferred: 1, total: 2 },
    criteria: [
      { id: "AC-01", status: "verified", how: "unit" },
      { id: "AC-02", status: "deferred", how: "test-full" },
    ],
    runs: [],
  };
  const ciDrawer = taskDrawer(ciTask);
  const textOf = (n) => typeof n === "string" ? n : (n && n.children ? n.children.map(textOf).join("") : "");
  const findAll = (n, pred, out = []) => {
    if (!n || typeof n === "string") return out;
    if (pred(n)) out.push(n);
    for (const c of n.children || []) findAll(c, pred, out);
    return out;
  };
  const h3 = findAll(ciDrawer, (n) => n.tag === "H3" && textOf(n).includes("Acceptance criteria"))[0];
  if (!h3 || textOf(h3) !== "Acceptance criteria · 1/2 · 1 in CI") {
    throw new Error("item 7: unexpected heading: " + (h3 ? textOf(h3) : "missing"));
  }
  const crits = findAll(ciDrawer, (n) => (n.attrs.class || "").split(/\\s+/).includes("crit"));
  if (crits.length !== 2) throw new Error("item 7: expected 2 criteria rows");
  const deferredMarker = textOf(crits[1].children[0]);
  if (deferredMarker === "○" || deferredMarker === "✓" || deferredMarker === "✕") {
    throw new Error("item 7: deferred criterion should not use ○/✓/✕, got: " + deferredMarker);
  }
  const deferredTitle = crits[1].children[2].attrs.title || "";
  if (deferredTitle !== "Checked by the PR's CI") {
    throw new Error("item 7: unexpected deferred title: " + deferredTitle);
  }
})().catch((e) => { console.error(e); process.exit(1); });
"""
    script = board_page_mod.page(token="tok").split("<script>")[2].split("</script>")[0]
    js_file = tmp_path / "page.js"
    js_file.write_text(dom_and_checks + script + checks, encoding="utf-8")
    done = subprocess.run(["node", str(js_file)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr


_DRAWER_JS_CASES: list[tuple[str, str]] = [
    ("desktop_change_drawer_lazily_parses_markdown", """
Object.defineProperty(Element.prototype, "dataset", {
  get() { return this._ds || (this._ds = {}); },
});
Element.prototype.addEventListener = function (type, fn) {
  (this._listeners = this._listeners || {})[type] = fn;
};
let mdCalls = 0;
const origMd = markdown;
markdown = (text) => { mdCalls++; return origMd(text); };
phone = false;
const change = { id: "CHG-1", title: "Feat", phase: "awaiting_approval", tasks: [], card: mkCard("Design ready") };
data = { repo: "r", tasks: [], changes: [change], ideas: [], counts: {}, providers: { installed: [] } };
ui.design["CHG-1"] = { markdown: "# Title\\nBody", digest: "d1", summary: { goal: "g", tasks: [], criteria: [] } };
const node = changeDrawer(change);
if (mdCalls !== 0) throw new Error("markdown() ran eagerly while full details were closed: " + mdCalls);
const findFull = (n) => n instanceof Element && n.tag === "DETAILS" && (n.attrs.class || "").includes("full")
  ? n : (n && n.children || []).map(findFull).find(Boolean);
const fullBox = findFull(node);
if (!fullBox) throw new Error("missing details.full");
fullBox.open = true;
fullBox._listeners.toggle({ target: fullBox, currentTarget: fullBox });
if (mdCalls !== 1) throw new Error("markdown() did not run when full details opened: " + mdCalls);
"""),
    ("open_task_caches_timeline_until_updated", """
let fetches = 0;
fetch = (url) => {
  if (String(url).includes("api/timeline")) fetches++;
  return Promise.resolve({ ok: true, status: 200, text: async () => JSON.stringify({ rounds: [] }) });
};
const board = (updated_at) => ({
  repo: "r",
  tasks: [{ id: "T-1", change: "CHG-1", title: "Task", state: "in_progress", column: "in_progress",
    updated_at, card: mkCard("Working"), runs: [], acceptance: { verified: 0, total: 0 } }],
  changes: [], ideas: [], counts: {}, providers: { installed: [] },
});
renderDrawer = () => {};
use(board("2027-01-01T00:00:00Z"));
openTask("T-1");
await new Promise((r) => setImmediate(r));
ui.drawer = null;
openTask("T-1");
await new Promise((r) => setImmediate(r));
if (fetches !== 1) throw new Error("expected cached timeline reuse, got fetches=" + fetches);
ui.drawer = null;
use(board("2027-01-01T00:01:00Z"));
openTask("T-1");
await new Promise((r) => setImmediate(r));
if (fetches !== 2) throw new Error("expected timeline refetch after updated_at changed, got fetches=" + fetches);
"""),
    ("use_evicts_timeline_when_updated_at_is_null", """
let fetches = 0;
fetch = (url) => {
  if (String(url).includes("api/timeline")) fetches++;
  return Promise.resolve({ ok: true, status: 200, text: async () => JSON.stringify({ rounds: [] }) });
};
const board = () => ({
  repo: "r",
  tasks: [{ id: "T-1", change: "CHG-1", title: "Task", state: "ready", column: "todo",
    updated_at: null, card: mkCard("Ready"), runs: [], acceptance: { verified: 0, total: 0 } }],
  changes: [], ideas: [], counts: {}, providers: { installed: [] },
});
renderDrawer = () => {};
use(board());
openTask("T-1");
await new Promise((r) => setImmediate(r));
ui.drawer = null;
use(board());
openTask("T-1");
await new Promise((r) => setImmediate(r));
if (fetches !== 2) throw new Error("expected timeline refetch when updated_at is null, got fetches=" + fetches);
"""),
    ("render_drawer_rerenders_on_task_fields_timeline_step_and_equal_length_design", """
let drawerDraws = 0;
const drawerEl = new Element("aside");
drawerEl.contains = () => false;
drawerEl.focus = () => {};
if (!document.body.classList.contains) document.body.classList.contains = () => false;
const origReplace = drawerEl.replaceChildren.bind(drawerEl);
drawerEl.replaceChildren = (...args) => { drawerDraws++; return origReplace(...args); };
const origGetById = document.getElementById;
document.getElementById = (id) => id === "drawer" ? drawerEl : origGetById(id);

const makeTask = (extra = {}) => ({
  id: "T-1", change: "CHG-1", title: "Task", state: "ready", column: "todo",
  updated_at: "2027-01-01T00:00:00Z", card: mkCard("Ready"), runs: [],
  acceptance: { verified: 0, total: 0 }, can_continue: false, ...extra,
});
use({
  repo: "r",
  tasks: [makeTask()],
  changes: [{ id: "CHG-1", title: "Feat", phase: "awaiting_approval", tasks: ["T-1"], card: mkCard("Design ready") }],
  ideas: [], counts: {}, providers: { installed: [] },
});
ui.timelines["T-1"] = { rounds: [{ round: 1, steps: [{ kind: "tool", label: "step A" }] }] };
ui.drawer = { kind: "task", id: "T-1" };
renderDrawer();
const initial = drawerDraws;
if (initial !== 1) throw new Error("expected initial drawer render, got " + initial);

// 1. Task field (can_continue) changes without updated_at changing.
data.tasks[0] = makeTask({ can_continue: true });
tasksById = new Map(data.tasks.map((t) => [t.id, t]));
renderDrawer();
if (drawerDraws !== 2) throw new Error("expected rerender when can_continue changed, got " + drawerDraws);

// 2. Timeline step changes in place (same round and step count).
ui.timelines["T-1"] = { rounds: [{ round: 1, steps: [{ kind: "tool", label: "step B" }] }] };
renderDrawer();
if (drawerDraws !== 3) throw new Error("expected rerender when timeline step changed in place, got " + drawerDraws);

// 3. Equal-length design markdown edit with same digest and title.
ui.drawer = { kind: "change", id: "CHG-1" };
ui.design["CHG-1"] = { digest: "d1", title: "Feat", markdown: "abc" };
renderDrawer();
if (drawerDraws !== 4) throw new Error("expected change drawer render, got " + drawerDraws);
ui.design["CHG-1"] = { digest: "d1", title: "Feat", markdown: "xyz" };
renderDrawer();
if (drawerDraws !== 5) throw new Error("expected rerender on equal-length markdown edit, got " + drawerDraws);
"""),
]


@pytest.fixture(scope="module")
def _drawer_js_results(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str | None]:
    return run_page_batch(tmp_path_factory.mktemp("board_drawer_js"), _DRAWER_JS_CASES, token="tok")


@pytest.mark.integration
def test_desktop_change_drawer_lazily_parses_markdown(
    _drawer_js_results: dict[str, str | None],
) -> None:
    err = _drawer_js_results["desktop_change_drawer_lazily_parses_markdown"]
    assert err is None, err


@pytest.mark.integration
def test_open_task_caches_timeline_until_updated(
    _drawer_js_results: dict[str, str | None],
) -> None:
    err = _drawer_js_results["open_task_caches_timeline_until_updated"]
    assert err is None, err


@pytest.mark.integration
def test_use_evicts_timeline_when_updated_at_is_null(
    _drawer_js_results: dict[str, str | None],
) -> None:
    err = _drawer_js_results["use_evicts_timeline_when_updated_at_is_null"]
    assert err is None, err


@pytest.mark.integration
def test_render_drawer_rerenders_on_task_fields_timeline_step_and_equal_length_design(
    _drawer_js_results: dict[str, str | None],
) -> None:
    err = _drawer_js_results["render_drawer_rerenders_on_task_fields_timeline_step_and_equal_length_design"]
    assert err is None, err
