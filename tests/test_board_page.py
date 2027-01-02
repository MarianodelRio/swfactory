from __future__ import annotations

import re
import shutil
import subprocess
from importlib import resources
from pathlib import Path
from types import SimpleNamespace

import pytest

from swfactory.board import page as board_page_mod
from swfactory.board import template as board_page
from swfactory.core.output import EXIT_USAGE, FactoryError


def _board_dir():
    return resources.files("swfactory").joinpath("templates/board")


def test_board_parts_exist_are_nonempty_and_under_line_limit() -> None:
    root = _board_dir()
    assert not root.joinpath("board.html").is_file()
    assert len(board_page.PARTS) >= 6

    all_parts = ("page.html", "styles.css", *board_page.PARTS)
    assert len(set(all_parts)) == len(all_parts)
    for rel in all_parts:
        part = root.joinpath(rel)
        assert part.is_file(), f"Missing board part: {rel}"
        text = part.read_text(encoding="utf-8")
        assert text.strip(), f"Empty board part: {rel}"
        assert len(text.splitlines()) < 800, f"Board part exceeds 800 lines: {rel}"


def test_board_template_uses_each_part_once_and_leaves_no_placeholders() -> None:
    root = _board_dir()
    skeleton = root.joinpath("page.html").read_text(encoding="utf-8")
    assert skeleton.count("/*__PART styles.css__*/") == 1
    assert skeleton.count("/*__PART js__*/") == 1

    assembled = board_page.template()
    assert "/*__PART" not in assembled

    css = root.joinpath("styles.css").read_text(encoding="utf-8").removesuffix("\n")
    assert assembled.count(css) == 1
    for rel in board_page.PARTS:
        js = root.joinpath(rel).read_text(encoding="utf-8").removesuffix("\n")
        assert assembled.count(js) == 1, f"Part {rel} not included exactly once"


def test_board_page_embeds_data_and_token() -> None:
    empty = board_page_mod.page()
    assert "__BOARD_DATA__" not in empty
    assert "__BOARD_TOKEN__" not in empty
    assert "const EMBEDDED = null;" in empty
    assert 'const TOKEN = "";' in empty

    live = board_page_mod.page({"tasks": [{"id": "T-1", "note": "<script>&</script>"}]}, "tok-123")
    assert "__BOARD_DATA__" not in live
    assert "__BOARD_TOKEN__" not in live
    assert 'const TOKEN = "tok-123";' in live
    assert '"id": "T-1"' in live
    assert "\\u003cscript\\u003e\\u0026\\u003c/script\\u003e" in live


def test_every_js_file_is_listed_in_parts() -> None:
    listed = {name.removeprefix("js/") for name in board_page.PARTS}
    on_disk = {entry.name for entry in _board_dir().joinpath("js").iterdir() if entry.name.endswith(".js")}
    assert on_disk == listed, "list each templates/board/js/*.js file in board_page.PARTS, in page order"


def test_field_focus_preserves_keyboard_focus_ring() -> None:
    css = _board_dir().joinpath("styles.css").read_text(encoding="utf-8")
    assert ".field:focus { outline: 0" not in css
    assert ".field:focus:not(:focus-visible) { outline: 0" in css


def test_volatile_and_unshown_keys_match() -> None:
    import json
    import re

    from swfactory.board.cache import UNSHOWN

    boot_js = _board_dir().joinpath("js", "boot.js").read_text(encoding="utf-8")
    match = re.search(r"const VOLATILE = new Set\((\[[\s\S]*?\])\);", boot_js)
    assert match is not None, "VOLATILE set not found in boot.js"
    array_literal = re.sub(r",\s*\]", "]", match.group(1))
    assert set(json.loads(array_literal)) == UNSHOWN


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


def test_snapshot_with_missing_folder_raises_usage_error(tmp_path) -> None:
    ctx = SimpleNamespace(main_checkout=tmp_path, store=SimpleNamespace(root=tmp_path))
    with pytest.raises(FactoryError) as exc:
        board_page_mod.snapshot(ctx, tmp_path, tmp_path / "missing" / "board.html")  # type: ignore[arg-type]
    assert exc.value.code == "usage_error" and exc.value.exit_code == EXIT_USAGE


def _calls(text: str, name: str) -> list[tuple[int, str]]:
    """Each `name(...)` call in `text` with its line, its arguments read up to the matching parenthesis."""
    found = []
    for match in re.finditer(re.escape(name) + r"\(", text):
        depth, end = 1, match.end()
        while depth and end < len(text):
            depth += {"(": 1, ")": -1}.get(text[end], 0)
            end += 1
        found.append((text.count("\n", 0, match.start()) + 1, text[match.end():end - 1]))
    return found


def test_no_null_child_is_given_to_replace_children() -> None:
    # `replaceChildren(null)` writes the text "null" (unlike `h()`, which skips null children), also when
    # the call spans several lines.
    for path in _board_dir().joinpath("js").iterdir():
        for number, args in _calls(path.read_text(encoding="utf-8"), "replaceChildren"):
            filtered = args.strip().endswith(".filter(Boolean)")  # `...[a, b ? c : null].filter(Boolean)`
            assert filtered or ": null" not in args, f"{path.name}:{number}"


_PAGE_JS_CASES: list[tuple[str, str]] = [
    ("text_only_update_skips_flip_and_tick_skips_closed_usage_panel", r"""(() => {
const assert = (cond, msg) => { if (!cond) throw new Error(msg); };
const assertEq = (got, want, msg) => {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    throw new Error(`${msg}: expected ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
  }
};

const byId = new Map();
const getEl = (id) => {
  if (!byId.has(id)) {
    const el = new Element("div");
    el.attrs.id = id;
    byId.set(id, el);
  }
  return byId.get(id);
};
document.getElementById = getEl;

let rectCalls = 0;
const rects = new Map();
let pendingRects = null;
const setNextRects = (entries) => { pendingRects = entries; };
const mainEl = getEl("main");
const origReplace = mainEl.replaceChildren.bind(mainEl);
mainEl.replaceChildren = (...nodes) => {
  if (pendingRects) {
    for (const [k, v] of pendingRects) rects.set(k, v);
    pendingRects = null;
  }
  return origReplace(...nodes);
};

const animations = [];
window.matchMedia = () => ({ matches: false, addEventListener: () => {} });
Object.defineProperty(Element.prototype, "dataset", {
  get() {
    const out = {};
    for (const [k, v] of Object.entries(this.attrs)) {
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        out[camel] = v;
      }
    }
    return out;
  },
});
Element.prototype.getAttribute = function (k) {
  return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null;
};
Element.prototype.contains = function (other) {
  if (other === this) return true;
  for (const c of this.children) {
    if (c instanceof Element && c.contains(other)) return true;
  }
  return false;
};
const matchesSelector = (el, sel) => sel.split(",").some((part) => {
  const m = part.trim().match(/^\[data-key\^="([^"]+)"\]$/);
  if (m) return (el.attrs["data-key"] || "").startsWith(m[1]);
  if (part.trim() === "[data-key]") return "data-key" in el.attrs;
  if (part.trim() === "[id]") return "id" in el.attrs;
  return false;
});
Element.prototype.querySelectorAll = function (sel) {
  const out = [];
  const walk = (node) => {
    for (const c of node.children) {
      if (!(c instanceof Element)) continue;
      if (matchesSelector(c, sel)) out.push(c);
      walk(c);
    }
  };
  walk(this);
  return out;
};
Element.prototype.getBoundingClientRect = function () {
  rectCalls += 1;
  const key = this.attrs["data-key"];
  return (key && rects.get(key)) || { left: 0, top: 0, width: 200, height: 100 };
};
Element.prototype.animate = function (keyframes, options) {
  animations.push({ key: this.attrs["data-key"], keyframes, options });
  return { cancel() {} };
};
Element.prototype.addEventListener = () => {};
Element.prototype.querySelector = () => null;
Element.prototype.classList = { add: () => {}, remove: () => {}, toggle: () => {} };
Element.prototype.cloneNode = function () { return new Element(this.tag); };

const makeData = (tasks) => ({
  repo: "demo",
  base: "main",
  counts: { planning: 0, development: 0 },
  providers: { installed: ["claude"], agent: "claude", reviewer: "claude" },
  usage: [{ provider: "claude", plan: "max", usage_status: "ok",
    session: { used_percent: 25, resets_at: "2099-01-01T00:00:00Z" },
    weekly: { used_percent: 10, resets_at: "2099-01-07T00:00:00Z" } }],
  groups: [],
  ideas: [],
  changes: [],
  rejected: [],
  tasks: tasks.map((t) => ({ ...t, card: mkCard("Working") })),
  quick: [],
});

use(makeData([
  { id: "T-1", change: "CHG-1", title: "First", column: "todo", state: "ready", next_step: "step 1" },
  { id: "T-2", change: "CHG-1", title: "Second", column: "in_progress", state: "in_progress", next_step: "step a" },
]));
ui.view = "development";
rects.set("card:T-1", { left: 10, top: 20, width: 200, height: 100 });
rects.set("card:T-2", { left: 260, top: 20, width: 200, height: 100 });
renderNow();

// 1. Text-only update skips both getBoundingClientRect passes.
rectCalls = 0;
animations.length = 0;
use(makeData([
  { id: "T-1", change: "CHG-1", title: "First (edited)", column: "todo", state: "ready", next_step: "step 2" },
  { id: "T-2", change: "CHG-1", title: "Second", column: "in_progress", state: "in_progress", next_step: "step b" },
]));
renderNow();
assertEq(rectCalls, 0, "text-only update does not call getBoundingClientRect");
assertEq(animations.length, 0, "text-only update does not animate");

// 2. Column change measures positions and animates moved card.
rectCalls = 0;
animations.length = 0;
use(makeData([
  { id: "T-1", change: "CHG-1", title: "First (edited)", column: "in_progress", state: "in_progress",
    next_step: "step 2" },
  { id: "T-2", change: "CHG-1", title: "Second", column: "in_progress", state: "in_progress", next_step: "step b" },
]));
setNextRects([["card:T-1", { left: 260, top: 140, width: 200, height: 100 }]]);
renderNow();
assert(rectCalls > 0, "column change measures getBoundingClientRect");
assertEq(animations.map((a) => a.key), ["card:T-1"], "moved card animates");

// 3. tick() with Config closed builds no DOM nodes.
let createdNodes = 0;
const origCreate = document.createElement.bind(document);
document.createElement = (tag) => { createdNodes += 1; return origCreate(tag); };
tick();
assertEq(createdNodes, 0, "tick() with closed Config drawer builds no nodes");
assertEq(getEl("config-drawer").children.length, 0, "closed Config drawer stays empty");

// 4. Opening the Config drawer builds and renders usage blocks.
setConfigOpen(true);
assert(createdNodes > 0, "opening Config drawer builds nodes");
assert(getEl("config-drawer").children.length > 0, "opened Config drawer renders content");
assert(getEl("config-drawer").textContent.includes("Claude"), "opened Config drawer includes usage");
})();"""),
    ("idea_form_posts_once_while_pending", """
let posts = 0;
fetch = () => { posts++; return new Promise(() => {}); };  // the server waits for the action lock
data = { repo: "r", tasks: [], changes: [], ideas: [], providers: { installed: [] } };
ui.ideaDraft = "Email a reminder";
ui.ideaOpen = true;
const submit = () => ideaComposer().children.at(-1).children.at(-1);
if (submit().attrs.disabled !== undefined) throw new Error("disabled before posting");
addIdea();
addIdea();  // a second click or Ctrl+Enter
if (posts !== 1) throw new Error("posted " + posts + " times");
if (submit().attrs.disabled === undefined) throw new Error("the submit button stays enabled while saving");
"""),
    ("old_tab_says_to_reload_after_board_restarts", """
fetch = () => Promise.resolve({ ok: false, status: 403, text: async () => "forbidden",
  json: async () => { throw new Error("not JSON"); } });
let said = "";
try { await postAction("api/tasks/todo", {}); } catch (error) { said = error.message; }
await fetchTokens("CHG-1-01");
await fetchTimeline("CHG-1-01");
for (const text of [said, ui.tokens["CHG-1-01"].error, ui.timelines["CHG-1-01"].error]) {
  if (!/reload the page/.test(text)) { console.error("the person reads: " + text); process.exit(1); }
}
"""),
    ("open_task_panel_reads_history_again_when_task_changes", """
const urls = [];
fetch = (url) => { urls.push(String(url)); return new Promise(() => {}); };
const board = (state) => ({ repo: "r", tasks: [{ id: "CHG-1-01", change: "CHG-1", title: "t", state,
  card: mkCard("Working"), runs: [], acceptance: { verified: 0, total: 0 }, column: "in_progress" }],
  changes: [], ideas: [], counts: {}, providers: { installed: [] } });
use(board("in_progress"));
ui.drawer = { kind: "task", id: "CHG-1-01" };
ui.timelines["CHG-1-01"] = { rounds: [] };  // what openTask fetched
const reads = () => urls.filter((u) => u.includes("api/timeline")).length;
use(board("in_progress"));
if (reads()) throw new Error("History is read although nothing changed");
use(board("to_merge"));
if (reads() !== 1) throw new Error("History is not read again: " + reads());
"""),
    ("reopening_design_after_failed_read_reads_it_again", """
let reads = 0;
fetch = (url) => {
  if (String(url).startsWith("api/design")) reads++;
  return Promise.reject(new Error("connection refused"));
};
data = { repo: "r", tasks: [], ideas: [], changes: [], providers: { installed: [] } };
renderDrawer = () => {};
openChange("CHG-1");
await new Promise((r) => setImmediate(r));
openChange("CHG-1");  // the board is back; the person opens it again
if (reads !== 2) { console.error("read " + reads + " time(s)"); process.exit(1); }
"""),
    ("late_answer_does_not_hide_config_panel", """
data = { repo: "r", tasks: [], changes: [], ideas: [], providers: { installed: [] } };
const open = new Set();
document.body.classList = { add: (c) => open.add(c), remove: (c) => open.delete(c), contains: (c) => open.has(c),
  toggle: (c, on) => { if (on) open.add(c); else open.delete(c); } };
renderConfig = () => {};
setConfigOpen(true);   // the person closed a task panel and opened Config
renderDrawer();        // what fetchTokens, fetchTimeline and fetchDesign call when they answer
if (!open.has("drawer-open")) throw new Error("the Config panel was closed");
"""),
    ("config_number_fields_show_stored_value_after_refused_change", """
Element.prototype.addEventListener = function (type, fn) { (this.on = this.on || {})[type] = fn; };
const find = (node, label) => node.attrs && node.attrs["aria-label"] === label ? node
  : (node.children || []).map((c) => find(c, label)).find(Boolean);
let shown = null, field = null;
const drawer = { replaceChildren: (node) => { shown = node; }, contains: (el) => el === field,
  querySelectorAll: () => [] };
document.getElementById = (id) => id === "config-drawer" ? drawer : new Element("div");
fetch = (url) => Promise.resolve(String(url) === "api/pilot/mode"
  ? { ok: false, status: 409, json: async () => ({ ok: false, error: { code: "lead_missing", message: "no" } }) }
  : { ok: true, status: 304 });
data = { repo: "r", tasks: [], changes: [], ideas: [], usage: [], providers: { installed: [] },
  pilot: { mode: "autopilot", quota_threshold: 90, max_running: 2 } };
configOpen = true;
for (const label of ["Tasks at once", "Quota threshold"]) {
  document.activeElement = null;
  configKey = "";
  renderConfig();
  const before = shown;
  field = find(shown, label);
  const stored = field.value;
  field.tagName = "INPUT";
  document.activeElement = field;  // the person types and presses Enter: the focus stays
  field.value = label === "Tasks at once" ? "5" : "60";
  await field.on.change();
  document.activeElement = null;
  renderConfig();
  if (shown === before || find(shown, label).value !== stored) {
    console.error(label + " keeps the refused value"); process.exit(1);
  }
}
"""),
    ("link_is_opened_when_first_poll_fails", """
let calls = 0;
const board = { repo: "r", tasks: [], ideas: [], counts: {}, providers: { installed: [] },
  changes: [{ id: "CHG-1", title: "c", phase: "approved", tasks: [], card: mkCard("Approved") }] };
fetch = (url) => {
  if (String(url) !== "api/board") return new Promise(() => {});
  if (++calls <= 2) return Promise.reject(new Error("connection refused"));
  return Promise.resolve({ ok: true, status: 200, headers: { get: () => "" },
    text: async () => JSON.stringify(board) });
};
location.hash = "#CHG-1";
renderDrawer = () => {};
await poll();  // the page's own first poll and this one fail
await new Promise((r) => setImmediate(r));
await poll();
if (!ui.drawer || ui.drawer.id !== "CHG-1") { console.error("the link was never opened"); process.exit(1); }
ui.drawer = null;
await poll();
if (ui.drawer) { console.error("a later poll opens the link again"); process.exit(1); }
"""),
    ("button_forwards_its_style", """
const node = button("Back", { style: "margin-left:0" });
if (node.attrs.style !== "margin-left:0") throw new Error("style dropped: " + node.attrs.style);
"""),
    ("design_read_is_checked_and_not_repeated", """
let reads = 0;
fetch = (url) => { if (String(url).startsWith("api/design")) reads++;
  return Promise.resolve({ ok: false, status: 502, statusText: "Bad Gateway", headers: { get: () => "" },
  text: async () => "", json: async () => { throw new SyntaxError("Unexpected token <"); } }); };
renderDrawer = () => {};
await Promise.all([fetchDesign("CHG-1"), fetchDesign("CHG-1")]);
if (reads !== 1) throw new Error("read " + reads + " times at once");
const error = String((ui.design["CHG-1"] || {}).error);
if (!/502/.test(error) || /Unexpected/.test(error)) throw new Error("the person reads: " + error);
await fetchDesign("CHG-1");
if (reads !== 2) throw new Error("a finished read is not read again: " + reads);
"""),
    ("board_poll_with_a_page_that_is_not_json_says_the_status", """
const banner = { hidden: true, textContent: "" };
document.getElementById = (id) => id === "banner" ? banner : new Element("div");
fetch = () => Promise.resolve({ ok: false, status: 502, statusText: "Bad Gateway", headers: { get: () => "" },
  text: async () => "<html>bad gateway</html>" });
await fetchBoard();
if (!/Bad Gateway/.test(banner.textContent) || /Unexpected|JSON/.test(banner.textContent)) {
  throw new Error("the person reads: " + banner.textContent);
}
"""),
    ("send_button_of_a_change_waits_while_its_tasks_are_sent", """
const task = (n) => ({ id: "CHG-1." + n, change: "CHG-1", title: "t" + n, state: "ready",
  column: "planning", todo: false, agent: "claude", reviewer: "codex", card: mkCard("To do"),
  acceptance: { verified: 0, total: 0 }, runs: [] });
const change = { id: "CHG-1", title: "c", phase: "approved", tasks: ["CHG-1.1", "CHG-1.2"], card: mkCard("Approved") };
use({ repo: "r", tasks: [task(1), task(2)], changes: [change], ideas: [], counts: {}, providers: { installed: [] } });
const buttons = (n) => !n || typeof n === "string" ? []
  : (n.tag === "BUTTON" ? [n] : []).concat(...n.children.map(buttons));
const send = () => buttons(featureRow(change))[0];
if (send().attrs.disabled !== undefined) throw new Error("disabled before sending");
ui.pending["todo:CHG-1.1"] = true; ui.pending["todo:CHG-1.2"] = true;  // what runBatch sets
if (send().attrs.disabled === undefined) throw new Error("the button stays enabled while its tasks are sent");
"""),
    ("rejected_row_opens_with_space", """
Element.prototype.addEventListener = function (type, fn) { (this.on = this.on || {})[type] = fn; };
data = { repo: "r", tasks: [], changes: [], ideas: [], providers: { installed: [] },
  rejected: [{ id: "CHG-9", title: "no", reason: "r", rejected_at: null }] };
ui.open.add("rejected");
let opened = "";
openChange = (id) => { opened = id; };
const find = (n) => !n || typeof n === "string" ? null
  : (n.attrs["data-key"] === "rejected:CHG-9" ? n : n.children.map(find).find(Boolean));
const row = find(rejectedBlock());
for (const key of [" ", "Enter"]) {
  opened = "";
  row.on.keydown({ key, target: row, currentTarget: row, preventDefault: () => {} });
  if (opened !== "CHG-9") throw new Error("key " + JSON.stringify(key) + " does not open the design");
}
"""),
    ("notification_permission_refused_is_caught", """
let caught = false;
const promise = { then: () => promise, catch: () => { caught = true; return promise; } };
global.Notification = { permission: "default", requestPermission: () => promise };
toggleNotify();
if (!caught) throw new Error("a refused permission request is left unhandled");
"""),
    ("tabs_follow_arrow_keys", """
const els = {};
document.getElementById = (id) => els[id] || (els[id] = new Element("div"));
let focused = "";
for (const view of ["planning", "development"]) {
  const tab = document.getElementById("tab-" + view);
  tab.dataset = { view };
  tab.focus = () => { focused = view; };
}
window.scrollTo = () => {};
planningView = developmentView = () => new Element("div");
flipCards = () => {}; tick = () => {};
data = { repo: "r", tasks: [], changes: [], ideas: [], counts: {}, providers: { installed: [] } };
ui.view = "planning";
for (const [key, want] of [["ArrowRight", "development"], ["ArrowRight", "planning"],
    ["ArrowLeft", "development"], ["Home", "planning"], ["End", "development"]]) {
  focused = "";
  tabKeydown({ key, target: els["tab-" + ui.view], preventDefault: () => {} });
  renderNow();
  if (ui.view !== want || focused !== want) throw new Error(key + " went to " + ui.view);
  for (const view of ["planning", "development"]) {
    const attrs = els["tab-" + view].attrs;
    if (attrs.tabindex !== (view === want ? "0" : "-1")) throw new Error(key + ": wrong tabindex on " + view);
    if (attrs["aria-selected"] !== String(view === want)) throw new Error(key + ": wrong aria-selected on " + view);
  }
}
"""),
    ("grok_agent_mark_and_usage_text", """
if (!AGENTS.grok || AGENTS.grok.name !== "Grok" || !AGENTS.grok.path || !AGENTS.grok.viewBox) {
  throw new Error("expected AGENTS.grok with name, viewBox, and SVG path");
}
if (!AGENTS.grok.color || !AGENTS.grok.bg) {
  throw new Error("expected AGENTS.grok color and bg");
}
if (agentName("grok") !== "Grok") throw new Error("unexpected agentName: " + agentName("grok"));
const mark = svg(AGENTS.grok.viewBox, AGENTS.grok.path, { color: AGENTS.grok.color });
if (!mark || !mark.attrs || mark.attrs.viewBox !== AGENTS.grok.viewBox || mark.children.length !== 1) {
  throw new Error("expected svg() to build mark for grok");
}
data = {
  providers: { installed: ["claude", "codex", "antigravity", "grok"] },
  usage: [
    { provider: "claude", usage_status: "not_available" },
    { provider: "codex", usage_status: "not_available" },
    { provider: "antigravity", usage_status: "not_available" },
    { provider: "grok", usage_status: "not_available" },
  ],
};
const panelText = usagePanel().map((n) => n.textContent).join("\\n");
if (!panelText.includes("Grok quota shows after its next session")) {
  throw new Error("missing grok usage reason in: " + panelText);
}
"""),
    ("hidden_tab_skips_tick", """
let qsaCalls = 0;
document.querySelectorAll = () => { qsaCalls++; return []; };
data = { repo: "r", tasks: [], changes: [], ideas: [], providers: { installed: ["claude"] }, usage: [] };
configOpen = true;
let configReplaces = 0;
document.getElementById = (id) => id === "config-drawer"
  ? { replaceChildren: () => { configReplaces++; }, contains: () => false, querySelectorAll: () => [] }
  : new Element("div");
document.hidden = true;
lastAtTick = 0;
tick();
if (qsaCalls !== 0) throw new Error("tick() queried [data-at] while hidden");
if (configReplaces !== 0) throw new Error("tick() rendered Config while hidden");
document.hidden = false;
tick();
if (qsaCalls !== 1) throw new Error("tick() did not query [data-at] when visible");
"""),
    ("fetch_board_skips_semantic_when_etag_changes", """
let replacerCalls = 0;
const origStringify = JSON.stringify;
JSON.stringify = (v, rep) => {
  if (typeof rep === "function") replacerCalls++;
  return origStringify(v, rep);
};
const board = { repo: "r", tasks: [], changes: [], ideas: [], counts: {}, providers: { installed: [] } };
data = board;
etag = "\\"e1\\"";
let rendered = 0;
render = () => { rendered++; };
fetch = () => Promise.resolve({
  ok: true, status: 200,
  headers: { get: (h) => h === "ETag" ? "\\"e2\\"" : "" },
  text: async () => origStringify(board),
});
await fetchBoard();
if (replacerCalls !== 0) throw new Error("semantic() ran despite changed ETag: " + replacerCalls);
if (rendered !== 1) throw new Error("render() did not run: " + rendered);
"""),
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
def _page_js_results(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str | None]:
    from test_board import run_page_batch

    return run_page_batch(tmp_path_factory.mktemp("board_page_js"), _PAGE_JS_CASES, token="tok")


@pytest.mark.integration
def test_text_only_update_skips_flip_and_tick_skips_closed_usage_panel(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["text_only_update_skips_flip_and_tick_skips_closed_usage_panel"]
    assert err is None, err


@pytest.mark.integration
def test_the_idea_form_posts_once_while_the_first_post_is_pending(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["idea_form_posts_once_while_pending"]
    assert err is None, err


@pytest.mark.integration
def test_an_old_tab_says_to_reload_after_the_board_restarts(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["old_tab_says_to_reload_after_board_restarts"]
    assert err is None, err


@pytest.mark.integration
def test_an_open_task_panel_reads_its_history_again_when_the_task_changes(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["open_task_panel_reads_history_again_when_task_changes"]
    assert err is None, err


@pytest.mark.integration
def test_reopening_a_design_after_a_failed_read_reads_it_again(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["reopening_design_after_failed_read_reads_it_again"]
    assert err is None, err


@pytest.mark.integration
def test_a_late_answer_does_not_hide_the_config_panel(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["late_answer_does_not_hide_config_panel"]
    assert err is None, err


@pytest.mark.integration
def test_the_config_number_fields_show_the_stored_value_after_a_refused_change(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["config_number_fields_show_stored_value_after_refused_change"]
    assert err is None, err


@pytest.mark.integration
def test_a_link_is_opened_when_the_first_poll_fails(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["link_is_opened_when_first_poll_fails"]
    assert err is None, err


@pytest.mark.integration
def test_a_button_keeps_the_style_it_is_given(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["button_forwards_its_style"]
    assert err is None, err


@pytest.mark.integration
def test_a_design_read_checks_the_status_and_is_not_repeated(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["design_read_is_checked_and_not_repeated"]
    assert err is None, err


@pytest.mark.integration
def test_a_board_poll_answered_with_a_page_that_is_not_json_says_the_status(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["board_poll_with_a_page_that_is_not_json_says_the_status"]
    assert err is None, err


@pytest.mark.integration
def test_the_send_button_of_a_change_waits_while_its_tasks_are_sent(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["send_button_of_a_change_waits_while_its_tasks_are_sent"]
    assert err is None, err


@pytest.mark.integration
def test_a_rejected_design_row_opens_with_space(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["rejected_row_opens_with_space"]
    assert err is None, err


@pytest.mark.integration
def test_a_refused_notification_permission_is_caught(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["notification_permission_refused_is_caught"]
    assert err is None, err


def test_a_snapshot_with_a_placeholder_in_a_text_is_still_valid_json() -> None:
    import json

    html = board_page_mod.page({"note": "see __BOARD_TOKEN__ in core.js"})
    line = next(line for line in html.splitlines() if line.startswith("const EMBEDDED = "))
    parsed = json.loads(line.removeprefix("const EMBEDDED = ").rstrip(";"))
    assert parsed == {"note": "see __BOARD_TOKEN__ in core.js"}

@pytest.mark.integration
def test_arrow_home_and_end_keys_move_between_the_tabs(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["tabs_follow_arrow_keys"]
    assert err is None, err


@pytest.mark.integration
def test_grok_agent_mark_and_usage_text(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["grok_agent_mark_and_usage_text"]
    assert err is None, err


@pytest.mark.integration
def test_hidden_tab_skips_tick(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["hidden_tab_skips_tick"]
    assert err is None, err


@pytest.mark.integration
def test_fetch_board_skips_semantic_when_etag_changes(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["fetch_board_skips_semantic_when_etag_changes"]
    assert err is None, err


@pytest.mark.integration
def test_desktop_change_drawer_lazily_parses_markdown(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["desktop_change_drawer_lazily_parses_markdown"]
    assert err is None, err


@pytest.mark.integration
def test_open_task_caches_timeline_until_updated(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["open_task_caches_timeline_until_updated"]
    assert err is None, err


@pytest.mark.integration
def test_use_evicts_timeline_when_updated_at_is_null(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["use_evicts_timeline_when_updated_at_is_null"]
    assert err is None, err


@pytest.mark.integration
def test_render_drawer_rerenders_on_task_fields_timeline_step_and_equal_length_design(
    _page_js_results: dict[str, str | None],
) -> None:
    err = _page_js_results["render_drawer_rerenders_on_task_fields_timeline_step_and_equal_length_design"]
    assert err is None, err
